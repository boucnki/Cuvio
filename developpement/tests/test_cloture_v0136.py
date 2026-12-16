"""V0.13.6 : clôture de la V0.13.

Médias : plus de rectangle de sélection qui suit la souris ; voix propre :
comparer avant / après et mesures ; sous-titres découpés au sens (jamais
après « la / de / et ») ; lignes équilibrées ; temps de lecture ; relecture
du français ; mots à vérifier ; noms des personnes dans le .srt.
"""

from __future__ import annotations

import json
import os
import shutil
import unittest
from pathlib import Path
from types import SimpleNamespace as N
from unittest import mock

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtWidgets import QApplication  # noqa: E402

from cuvio.core.models import Project, Speaker, SubtitleCue, SubtitleWord  # noqa: E402
from cuvio.services import transcription_service as ts  # noqa: E402

S = 1_000_000
ROOT = Path(__file__).resolve().parents[2]


def _app():
    return QApplication.instance() or QApplication([])


def _segments(text: str, start: float = 0.0, step: float = 0.28) -> list:
    words, t = [], start
    for token in text.split():
        words.append(N(word=" " + token, start=t, end=t + step - 0.04, probability=0.95))
        t += step
    return [N(start=start, end=t, text=" " + text, words=words)]


class MediaListTests(unittest.TestCase):
    def test_stuck_selection_rectangle_is_released(self) -> None:
        from PySide6.QtCore import QEvent, QPoint, QPointF, Qt
        from PySide6.QtGui import QMouseEvent
        from PySide6.QtWidgets import QAbstractItemView, QListWidgetItem

        from cuvio.ui.media_library_widget import MediaLibraryWidget

        _app()
        widget = MediaLibraryWidget()
        widget.resize(400, 400)
        widget.show()
        items = widget.list_widget
        item = QListWidgetItem("PXL.mp4")
        item.setData(Qt.ItemDataRole.UserRole, "m1")
        items.addItem(item)
        item.setSelected(True)
        # Bouton relâché sur la timeline : la liste croit encore glisser.
        items.setState(QAbstractItemView.State.DragSelectingState)
        point = QPointF(200, 300)
        # Windows livre encore les déplacements à la liste (elle garde la
        # souris) ; ici on les lui passe directement.
        items.mouseMoveEvent(QMouseEvent(
            QEvent.Type.MouseMove, point, QPointF(items.viewport().mapToGlobal(QPoint(200, 300))),
            Qt.MouseButton.NoButton, Qt.MouseButton.NoButton, Qt.KeyboardModifier.NoModifier))
        self.assertEqual(items.state(), QAbstractItemView.State.NoState)
        self.assertEqual([entry.text() for entry in items.selectedItems()], ["PXL.mp4"])


class CaptionLayoutTests(unittest.TestCase):
    def test_no_caption_ends_on_an_article(self) -> None:
        segments = _segments("En fait, c'est quoi la santé mentale ? "
                             "Quand on parle de santé mentale, on parle souvent de dépression.")
        for max_words in (3, 5):
            texts = [cue.text for cue in ts.cues_from_whisper_segments(
                segments, duration_us=60 * S, max_words=max_words)]
            for text in texts:
                last = text.split()[-1]
                self.assertNotIn(ts._bare(last), {"la", "de", "le", "et", "qui"}, texts)  # noqa: SLF001

    def test_lines_are_balanced_between_word_groups(self) -> None:
        text = ts._caption_text("Mais est-ce que tu savais que la santé mentale, ça concerne", 2)  # noqa: SLF001
        first, second = text.split("\n")
        self.assertNotIn(ts._bare(first.split()[-1]), ts._WEAK_ENDINGS)  # noqa: SLF001
        self.assertLess(abs(len(first) - len(second)), 20)
        self.assertEqual(ts._caption_text("Bonjour à tous", 2), "Bonjour à tous")  # noqa: SLF001

    def test_automatic_mode_cuts_on_meaning_and_gives_reading_time(self) -> None:
        segments = _segments(
            "Selon l'OMS, c'est un état de bien-être qui nous permet de faire face "
            "aux difficultés de la vie, d'apprendre, de travailler et de trouver notre "
            "place dans la société.", step=0.22)
        segments += _segments("Concrètement, elle concerne notre façon de penser.",
                              start=segments[-1].end + 1.5, step=0.22)
        cues = ts.cues_from_whisper_segments(segments, duration_us=60 * S, max_words=0)
        for cue in cues:
            last = cue.text.split()[-1]
            self.assertNotIn(ts._bare(last), ts._WEAK_ENDINGS, cue.text)  # noqa: SLF001
            for line in cue.text.split("\n")[:-1]:
                self.assertNotIn(ts._bare(line.split()[-1]), ts._WEAK_ENDINGS, cue.text)  # noqa: SLF001
        # Le dernier sous-titre reste ≥ 1 s (lecture), sans chevauchement.
        self.assertGreaterEqual(cues[-1].end_us - cues[-1].start_us, S)
        self.assertTrue(all(a.end_us <= b.start_us for a, b in zip(cues, cues[1:])))

    def test_real_transcript_quality(self) -> None:
        """Sur un vrai vlog (mots et temps de Whisper), comparés à la V0.13.5."""

        path = Path(__file__).parent / "donnees" / "whisper_sante_mentale.json"
        if not path.is_file():
            self.skipTest("données absentes")
        data = json.loads(path.read_text(encoding="utf-8"))
        segments = [N(start=s["start"], end=s["end"], text=s["text"],
                      words=[N(word=w["text"], start=w["start"], end=w["end"],
                               probability=w.get("probability")) for w in s["words"]])
                    for s in data]
        duration = int(max(s.end for s in segments) * S) + S
        for max_words, limit in ((0, 0), (5, 0), (3, 4)):
            cues = ts.cues_from_whisper_segments(segments, duration_us=duration,
                                                 max_words=max_words)
            weak = sum(1 for cue in cues
                       if ts._bare(cue.text.split()[-1]) in ts._WEAK_ENDINGS)  # noqa: SLF001
            self.assertLessEqual(weak, limit, (max_words, weak))


class PolishTests(unittest.TestCase):
    def test_french_capitals_and_loops(self) -> None:
        words = [N(word=t, start=i * 0.2, end=i * 0.2 + 0.15, probability=0.9)
                 for i, t in enumerate([" A", " l'inverse,", " Ca", " va.", " Il", " a", " dit",
                                        " Ecoute."])]
        segment = N(start=0, end=2, text=" A l'inverse, Ca va. Il a dit Ecoute.", words=words)
        fixed = ts.polish_segments([segment], "fr")[0]
        self.assertEqual(fixed.text, " À l'inverse, Ça va. Il a dit Écoute.")
        self.assertEqual([w.word for w in fixed.words][5], " a")
        self.assertEqual(ts.polish_segments([segment], "en")[0].text, segment.text)
        loop = [N(start=i, end=i + 1, text="Merci.", words=[]) for i in range(6)]
        self.assertEqual(len(ts.polish_segments(loop, "fr")), 2)


class ReviewTests(unittest.TestCase):
    def test_uncertain_words_are_marked_and_cleared(self) -> None:
        from cuvio.ui.subtitle_window import SubtitleWindow, uncertain_words

        _app()
        cue = SubtitleCue(start_us=0, end_us=2 * S, text="On a vu TikTok Kids", words=[
            SubtitleWord("On", 0, 200_000, 0.9), SubtitleWord("a", 200_000, 300_000, 0.9),
            SubtitleWord("vu", 300_000, 500_000, 0.9),
            SubtitleWord("TikTok", 500_000, 900_000, 0.3),
            SubtitleWord("Kids", 900_000, 1_300_000, 0.2)])
        other = SubtitleCue(start_us=3 * S, end_us=4 * S, text="Super.",
                            words=[SubtitleWord("Super.", 3 * S, 3_500_000, 0.99)])
        self.assertEqual(uncertain_words(cue), ["TikTok", "Kids"])
        project = Project()
        project.subtitles = [cue, other]
        window = SubtitleWindow()
        window.set_project(project)
        self.assertIn("1", window.review_button.text())
        self.assertIn("⚠", window.table.item(0, 0).text())
        window.table.selectRow(1)
        window.review_button.click()
        self.assertEqual(window._selected_rows(), [0])  # noqa: SLF001
        sent = []
        window.subtitlesChanged.connect(lambda cues, label, _m: sent.append(cues))
        window._apply_editor()  # noqa: SLF001 - relu tel quel : validé
        self.assertEqual(uncertain_words(sent[-1][0]), [])

    def test_speaker_names_in_files(self) -> None:
        from cuvio.services.subtitle_service import serialize_srt
        from cuvio.ui.subtitle_window import with_speaker_names

        cues = [SubtitleCue(start_us=0, end_us=S, text="Tu viens ?", speaker="p1"),
                SubtitleCue(start_us=S, end_us=2 * S, text="J'arrive.", speaker="p2"),
                SubtitleCue(start_us=2 * S, end_us=3 * S, text="Vite !", speaker="p2")]
        named = with_speaker_names(cues, {"p1": "Clément", "p2": "Loulou"})
        self.assertEqual([c.text for c in named],
                         ["Clément : Tu viens ?", "Loulou : J'arrive.", "Vite !"])
        self.assertIn("Loulou : J'arrive.", serialize_srt(named))
        self.assertEqual(cues[0].text, "Tu viens ?")       # originaux intacts


@unittest.skipUnless(shutil.which("ffmpeg") and (ROOT / "exemples" / "voix-a-nettoyer.wav").is_file(),
                     "FFmpeg ou exemple absent")
class CleanVoiceProofTests(unittest.TestCase):
    def test_analysis_measures_before_and_after(self) -> None:
        from cuvio.controllers.voice_controller import VoiceWorker
        from cuvio.engines.timeline_engine import TimelineEngine
        from cuvio.services.media_library import MediaLibrary

        _app()
        project = Project()
        asset, _ = MediaLibrary().import_file(project, str(ROOT / "exemples" / "voix-a-nettoyer.wav"))
        clip = TimelineEngine(project.timeline).insert_media(asset, 0)
        worker = VoiceWorker(project, "analyze", [clip.id], settings={"intensity": "normal"})
        results = []
        worker.done.connect(lambda _task, result: results.append(result))
        worker.run()
        result = results[0]
        self.assertEqual(result["hum_hz"], 50)
        before, after = result["effect"]["before"], result["effect"]["after"]
        self.assertLess(after["noise_db"], before["noise_db"] - 5.0)
        self.assertGreater(after["gap_db"], before["gap_db"] + 5.0)

    def test_compare_bypasses_preview_only(self) -> None:
        from cuvio.core.audio_enhancement import PREVIEW_VOICE_BYPASS, preview_voice_bypassed
        from cuvio.core.models import TimelineClip

        clip = TimelineClip(id="v", media_id="x", timeline_start_us=0, source_in_us=0,
                            source_out_us=S, voice_enhancement_enabled=True,
                            voice_settings={"intensity": "normal"})
        PREVIEW_VOICE_BYPASS.add("*")
        try:
            self.assertTrue(preview_voice_bypassed(clip))
            # L'export ne consulte pas cet ensemble : sa chaîne reste complète.
            from cuvio.core.audio_enhancement import voice_enhancement_filter

            self.assertIn("afftdn", voice_enhancement_filter(clip))
        finally:
            PREVIEW_VOICE_BYPASS.clear()
        self.assertFalse(preview_voice_bypassed(clip))

    def test_voice_gain_goes_beyond_six_db(self) -> None:
        from cuvio.core.audio_enhancement import voice_chain_filters

        chain = voice_chain_filters({"gain_db": 11.4})
        self.assertIn("volume=11.4dB", chain)
        self.assertLess(chain.index("volume=11.4dB"),
                        next(i for i, f in enumerate(chain) if f.startswith("acompressor")))


class PanelTests(unittest.TestCase):
    def test_compare_button_and_effect(self) -> None:
        from cuvio.ui.voice_panel import VoicePanel

        _app()
        panel = VoicePanel()
        toggled = []
        panel.compareToggled.connect(toggled.append)
        panel.compare_button.click()
        panel.compare_button.click()
        self.assertEqual(toggled, [True, False])
        panel.suggest({"hum_hz": None, "effect": {
            "before": {"noise_db": -30.7, "voice_db": -26.6, "gap_db": 4.1},
            "after": {"noise_db": -38.3, "voice_db": -26.7, "gap_db": 11.6}}})
        self.assertFalse(panel.effect_label.isHidden())
        self.assertIn("-31 → -38", panel.effect_label.text())


if __name__ == "__main__":
    unittest.main()
