"""V0.13.0 : transcription multilingue, sous-titres traduits, pistes par langue."""

from __future__ import annotations

import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
sys.path.insert(0, str(Path(__file__).resolve().parent))

from PySide6.QtWidgets import QApplication  # noqa: E402

from cuvio.core.models import Project, SubtitleCue  # noqa: E402

S = 1_000_000


def _cues(*texts) -> list[SubtitleCue]:
    return [SubtitleCue(start_us=i * S, end_us=(i + 1) * S, text=t) for i, t in enumerate(texts)]


def _project() -> Project:
    project = Project()
    project.subtitles = _cues("Bonjour à tous,", "je vous explique tout.")
    project.subtitle_language = "fr"
    return project


class LanguageTrackTests(unittest.TestCase):
    def test_round_trip_and_feature_flag(self) -> None:
        from cuvio.core.subtitle_languages import store_language

        project = _project()
        store_language(project, "en", _cues("Hello everyone,", "I explain everything."),
                       project.subtitle_track, translated_from="fr")
        data = project.to_dict()
        self.assertIn("subtitle_languages_v1", data["required_features"])
        copy = Project.from_dict(data)
        self.assertEqual(copy.subtitle_language, "fr")
        self.assertEqual(copy.subtitle_languages[0].language, "en")
        self.assertEqual(copy.subtitle_languages[0].translated_from, "fr")
        self.assertEqual(copy.subtitle_languages[0].cues[1].text, "I explain everything.")

    def test_old_projects_are_unchanged(self) -> None:
        project = Project()
        project.subtitles = _cues("Salut")
        data = project.to_dict()
        self.assertNotIn("subtitle_languages", data)
        self.assertNotIn("subtitle_languages_v1", data["required_features"])

    def test_switch_keeps_text_and_style_per_language(self) -> None:
        from cuvio.core.subtitle_languages import project_languages, store_language, switch_language

        project = _project()
        project.subtitle_track.position_y_percent = 70.0
        english = Project().subtitle_track
        english.position_y_percent = 30.0
        store_language(project, "en", _cues("Hello"), english, translated_from="fr")
        self.assertTrue(switch_language(project, "en"))
        self.assertEqual(project.subtitles[0].text, "Hello")
        self.assertEqual(project.subtitle_track.position_y_percent, 30.0)
        self.assertEqual(project_languages(project), ["en", "fr"])
        switch_language(project, "fr")
        self.assertEqual(project.subtitles[0].text, "Bonjour à tous,")
        self.assertEqual(project.subtitle_track.position_y_percent, 70.0)

    def test_remove_and_project_for_export(self) -> None:
        from cuvio.core.subtitle_languages import (
            project_with_language, remove_language, store_language)

        project = _project()
        store_language(project, "es", _cues("Hola"), project.subtitle_track)
        copy = project_with_language(project, "es")
        self.assertEqual(copy.subtitles[0].text, "Hola")
        self.assertEqual(project.subtitles[0].text, "Bonjour à tous,")   # original intact
        self.assertTrue(remove_language(project, "fr"))                   # active : bascule
        self.assertEqual(project.subtitle_language, "es")
        self.assertFalse(remove_language(project, "es"))                  # la dernière reste


class TranslationTests(unittest.TestCase):
    def test_sentences_are_translated_together_and_keep_times(self) -> None:
        from cuvio.services.translation_service import translate_cues

        cues = _cues("Bonjour à tous,", "je vous explique tout.", "C'est parti !")
        seen = []

        def fake(text):
            seen.append(text)
            return {"Bonjour à tous, je vous explique tout.":
                    "Hello everyone, I will explain everything.",
                    "C'est parti !": "Let's go!"}[text]

        result = translate_cues(cues, fake, target_language="en")
        self.assertEqual(seen, ["Bonjour à tous, je vous explique tout.", "C'est parti !"])
        self.assertEqual([(c.start_us, c.end_us) for c in result],
                         [(0, S), (S, 2 * S), (2 * S, 3 * S)])
        self.assertEqual(result[0].text, "Hello everyone,")
        self.assertEqual(result[1].text, "I will explain everything.")
        # Mots répartis dans chaque sous-titre (effets mot à mot).
        self.assertEqual([w.text for w in result[1].words], ["I", "will", "explain", "everything."])
        self.assertEqual(result[1].words[0].start_us, S)
        self.assertLessEqual(result[1].words[-1].end_us, 2 * S)

    def test_cue_by_cue_mode_and_cjk(self) -> None:
        from cuvio.services.translation_service import CUES, translate_cues

        cues = _cues("Bonjour à tous,", "je vous explique tout.")
        result = translate_cues(cues, lambda t: t.upper(), target_language="de", mode=CUES)
        self.assertEqual([c.text for c in result], ["BONJOUR À TOUS,", "JE VOUS EXPLIQUE TOUT."])
        japanese = translate_cues(cues, lambda t: "皆さんこんにちは、全部説明します。",
                                  target_language="ja")
        self.assertEqual("".join(c.text for c in japanese), "皆さんこんにちは、全部説明します。")
        self.assertNotIn(" ", japanese[0].text)

    def test_fewer_words_than_captions_extends_the_previous(self) -> None:
        from cuvio.services.translation_service import translate_cues

        cues = _cues("Alors,", "euh,", "voilà.")
        result = translate_cues(cues, lambda t: "So.", target_language="en")
        self.assertEqual(len(result), 1)
        self.assertEqual((result[0].start_us, result[0].end_us), (0, 3 * S))

    def test_missing_engine_is_a_clear_error(self) -> None:
        from cuvio.services.translation_service import TranslationError, TranslationService

        service = TranslationService(directory=Path(tempfile.mkdtemp()))
        with mock.patch.object(TranslationService, "available", staticmethod(lambda: False)):
            with self.assertRaises(TranslationError):
                service.translate_cues(_cues("Salut"), "fr", "en")

    def test_pivot_through_english(self) -> None:
        from cuvio.services.translation_service import TranslationError, TranslationService

        class Engine:
            def __init__(self, tag):
                self.tag = tag

            def translate_long(self, text):
                return f"{text}>{self.tag}"

        def load(self, source, target):
            if "en" not in (source, target):
                raise TranslationError("pas de modèle direct")
            return Engine(target)

        service = TranslationService(directory=Path(tempfile.mkdtemp()))
        with mock.patch.object(TranslationService, "available", staticmethod(lambda: True)), \
                mock.patch.object(TranslationService, "_load", load):
            self.assertEqual(service.translator("fr", "es")("salut"), "salut>en>es")


class TranscriptionLanguageTests(unittest.TestCase):
    def test_hints_for_main_languages_and_cjk_spacing(self) -> None:
        from cuvio.core.subtitle_languages import MAIN_LANGUAGES
        from cuvio.services.transcription_service import (
            PUNCTUATION_HINTS, _normalize_transcript_text)

        self.assertTrue(set(MAIN_LANGUAGES) <= set(PUNCTUATION_HINTS))
        self.assertEqual(_normalize_transcript_text("今日 は 晴れ です 。"), "今日は晴れです。")
        self.assertEqual(_normalize_transcript_text("Hello , world !"), "Hello, world!")

    def test_detected_language_goes_to_its_track(self) -> None:
        from cuvio.controllers.app_controller import AppController
        from cuvio.core.subtitle_languages import store_language

        QApplication.instance() or QApplication([])
        playback = mock.MagicMock()
        playback.timeline_position_us = 0
        controller = AppController(playback)
        controller.project.subtitles = _cues("Hello")
        controller.project.subtitle_language = "en"
        store_language(controller.project, "fr", _cues("Bonjour"), controller.project.subtitle_track)
        controller.set_subtitles(_cues("Salut tout le monde"), language="fr")
        self.assertEqual(controller.project.subtitle_language, "fr")
        self.assertEqual(controller.project.subtitles[0].text, "Salut tout le monde")
        self.assertEqual(controller.project.subtitle_languages[0].language, "en")
        controller.undo()
        self.assertEqual(controller.project.subtitle_language, "en")

    def test_translation_is_one_undo_step(self) -> None:
        from cuvio.controllers.app_controller import AppController

        QApplication.instance() or QApplication([])
        playback = mock.MagicMock()
        playback.timeline_position_us = 0
        controller = AppController(playback)
        controller.project.subtitles = _cues("Bonjour")
        controller.add_translated_subtitles("en", _cues("Hello"), "fr")
        self.assertEqual(controller.project.subtitle_language, "en")
        self.assertEqual(controller.project.subtitle_translated_from, "fr")
        self.assertEqual(controller.project.subtitle_languages[0].language, "fr")
        self.assertTrue(controller.switch_subtitle_language("fr"))
        self.assertEqual(controller.project.subtitles[0].text, "Bonjour")
        controller.undo()
        controller.undo()
        self.assertFalse(controller.project.subtitle_languages)
        self.assertEqual(controller.project.subtitles[0].text, "Bonjour")


class InterfaceTests(unittest.TestCase):
    def setUp(self) -> None:
        QApplication.instance() or QApplication([])

    def test_subtitle_window_languages(self) -> None:
        from cuvio.core.subtitle_languages import store_language
        from cuvio.ui.subtitle_window import SubtitleWindow, TranslationDialog

        window = SubtitleWindow()
        project = _project()
        window.set_project(project)
        self.assertFalse(window.track_language_combo.isEnabled())       # une seule langue
        self.assertTrue(window.translate_button.isEnabled())
        sent = []
        window.transcriptionRequested.connect(sent.append)
        window.language_combo.setCurrentIndex(window.language_combo.findData(None))
        window._request_transcription = window._request_transcription  # noqa: PLW0127
        window.transcriptionRequested.emit((window.language_combo.currentData(),
                                            window.transcription_profile()))
        self.assertEqual(sent[-1], (None, "fast"))
        store_language(project, "en", _cues("Hello"), project.subtitle_track, translated_from="fr")
        window.set_project(project)
        self.assertEqual(window.track_language_combo.count(), 2)
        self.assertIn("traduit", window.track_language_combo.itemText(1))
        dialog = TranslationDialog(project)
        self.assertEqual(dialog.source_language(), "fr")
        self.assertEqual(dialog.targets(), ["en"])

    def test_export_one_video_per_language_with_subtitle_files(self) -> None:
        from test_export_v061 import CPU
        from test_export_v061 import project as base_project

        from cuvio.core.subtitle_languages import store_language
        from cuvio.ui.export_dialog import ExportDialog

        project = base_project()
        project.subtitles = _cues("Bonjour")
        project.subtitle_language = "fr"
        project.subtitle_track.burn_in = True
        store_language(project, "en", _cues("Hello"), project.subtitle_track, translated_from="fr")
        with tempfile.TemporaryDirectory() as directory:
            dialog = ExportDialog(mock.MagicMock(), project, Path(directory) / "Film.mp4")
            dialog._encoders = CPU
            dialog.sidecar_checkbox.setChecked(True)
            dialog.per_language_checkbox.setChecked(True)
            jobs = dialog.build_jobs()
            self.assertEqual([Path(job.output).name for job in jobs], ["Film_FR.mp4", "Film_EN.mp4"])
            self.assertEqual(jobs[1].project.subtitles[0].text, "Hello")
            self.assertEqual(Path(jobs[1].sidecar_path).name, "Film_EN.srt")
            self.assertEqual(project.subtitle_language, "fr")            # projet ouvert intact
            dialog.per_language_checkbox.setChecked(False)
            dialog.language_combo.setCurrentIndex(1)
            jobs = dialog.build_jobs()
            self.assertEqual(len(jobs), 1)
            self.assertEqual(jobs[0].project.subtitles[0].text, "Hello")
            self.assertEqual([Path(p).name for p, _cues in jobs[0].extra_sidecars], ["Film.fr.srt"])


if __name__ == "__main__":
    unittest.main()
