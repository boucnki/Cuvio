"""V0.13.4 : retours de Clément sur les sous-titres.

.srt sur une ligne, qui parle (bon nombre de personnes, numéros), Typewriter
fluide en lecture, couleur du contour, transcription plus précise, fenêtre
en trois onglets.
"""

from __future__ import annotations

import itertools
import json
import os
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtWidgets import QApplication  # noqa: E402

from cuvio.core.models import (  # noqa: E402
    Project, Speaker, SubtitleCue, SubtitleWord, TitleStyle,
)

S = 1_000_000
DATA = Path(__file__).resolve().parent / "donnees"


def _app():
    return QApplication.instance() or QApplication([])


def _typewriter_project() -> Project:
    from cuvio.core.subtitle_styles import subtitle_style_definition

    project = Project()
    project.settings.width, project.settings.height = 1080, 1920
    track = project.subtitle_track
    for key, value in subtitle_style_definition("typewriter").track_values().items():
        if key == "style":
            track.style = TitleStyle.from_dict({**track.style.to_dict(), **value})
        elif hasattr(track, key):
            setattr(track, key, value)
    track.burn_in = True
    cues, t = [], 0
    for sentence in ("ça concerne tout le monde, même ceux qui n'ont aucun trouble",
                     "Mais alors, c'est quoi au juste ?"):
        words, start = [], t
        for word in sentence.split():
            length = 100_000 + 30_000 * len(word)
            words.append(SubtitleWord(word, t, t + length))
            t += length + 20_000
        cues.append(SubtitleCue(start_us=start, end_us=t + 100_000, text=sentence, words=words))
        t += 300_000
    project.subtitles = cues
    return project


class SrtTests(unittest.TestCase):
    def test_no_forced_line_break_in_files(self) -> None:
        from cuvio.services.subtitle_service import serialize_srt, serialize_vtt

        cues = [SubtitleCue(start_us=0, end_us=2 * S,
                            text="même ceux qui\nn'ont aucun *trouble* psychique ?")]
        srt = serialize_srt(cues)
        self.assertIn("même ceux qui n'ont aucun trouble psychique ?", srt)
        self.assertEqual(srt.count("\n"), 3)       # numéro, temps, une ligne, fin
        self.assertIn("qui n'ont", serialize_vtt(cues))


@unittest.skipUnless((DATA / "voix_3_personnes_vlog.wav").is_file(), "données absentes")
class SpeakerCountTests(unittest.TestCase):
    def test_vlog_like_audio_finds_the_right_count(self) -> None:
        """Voix loin du micro, écho, bruit : la V0.13.3 y voyait 4 personnes."""

        try:
            import onnxruntime  # noqa: F401
        except Exception:  # noqa: BLE001
            self.skipTest("ONNX Runtime absent")
        from cuvio.services.speaker_service import (
            diarize, load_wav_mono16k, model_path, sentence_breaks,
        )

        if not model_path().is_file():
            self.skipTest("modèle absent")
        data = json.loads((DATA / "voix_3_personnes_vlog.json").read_text(encoding="utf-8"))
        units = [(round(a * S), round(b * S)) for u in data for _w, a, b in u["words"]]
        texts = [w for u in data for w, _a, _b in u["words"]]
        truth = [u["speaker"] for u in data for _w in u["words"]]
        samples = load_wav_mono16k(DATA / "voix_3_personnes_vlog.wav")
        result = diarize(samples, units, breaks=sentence_breaks(texts))
        self.assertEqual(result.count, 3)
        best = max(
            sum(1 for p, t in zip(result.unit_speakers, truth) if mapping[p] == t)
            for mapping in itertools.permutations(range(3)))
        self.assertGreaterEqual(best / len(truth), 0.95)

    def test_same_voice_split_in_two_is_merged(self) -> None:
        import numpy as np

        from cuvio.services.speaker_service import (
            MERGE_SIMILARITY, _agglomerate, _compact, cluster_voices,
        )

        rng = np.random.default_rng(3)
        voice_a, voice_b = rng.standard_normal(192), rng.standard_normal(192)
        # Morceaux courts et bruités : deux « sous-voix » de A (intonation
        # différente) et B. Le regroupement morceau par morceau en fait 10.
        drift = rng.standard_normal(192)
        vectors = []
        for base, count in ((voice_a + 0.4 * drift, 6), (voice_a - 0.4 * drift, 6), (voice_b, 6)):
            for _ in range(count):
                vector = base + 1.2 * rng.standard_normal(192)
                vectors.append(vector / np.linalg.norm(vector))
        vectors, weights = np.asarray(vectors), np.full(18, 1.5)
        old = _compact(_agglomerate(vectors, weights, num_speakers=None, threshold=0.55))
        self.assertGreater(len(set(old.tolist())), 3)
        labels = cluster_voices(vectors, weights)
        self.assertGreater(MERGE_SIMILARITY, 0.45)
        self.assertEqual(len(set(labels.tolist())), 2)
        self.assertEqual(len(set(labels[:12].tolist())), 1)


class SpeakerNamesTests(unittest.TestCase):
    def test_default_names_are_renumbered(self) -> None:
        """Deux personnes après cinq : « Personne 1, 2 », pas « 1, 4 »."""

        from cuvio.services.speaker_assign import apply_detection, detection_units

        cue = SubtitleCue(start_us=0, end_us=2 * S, text="Salut toi ça va",
                          words=[SubtitleWord("Salut", 0, 300_000),
                                 SubtitleWord("toi", 350_000, 600_000),
                                 SubtitleWord("ça", 1_000_000, 1_200_000),
                                 SubtitleWord("va", 1_250_000, 1_500_000)],
                          speaker="p4")
        existing = [Speaker("p1", "Personne 1", "#ffd84d"),
                    Speaker("p4", "Personne 4", "#7dff8a"),
                    Speaker("p5", "Loulou", "#ff9a3c")]
        units, _texts, owners = detection_units([cue])
        result, speakers = apply_detection([cue], owners, [0, 0, 1, 1], units,
                                           existing=existing)
        self.assertEqual([s.name for s in speakers], ["Personne 1", "Personne 2"])
        self.assertEqual(speakers[0].id, "p4")          # même personne, même couleur
        self.assertEqual(speakers[0].color, "#7dff8a")

    def test_custom_names_are_kept(self) -> None:
        from cuvio.services.speaker_assign import _renumbered

        speakers = _renumbered([Speaker("p3", "Personne 3"), Speaker("p7", "Loulou"),
                                Speaker("p9", "Personne 9")])
        self.assertEqual([s.name for s in speakers], ["Personne 1", "Loulou", "Personne 2"])


class TypewriterPlaybackTests(unittest.TestCase):
    def test_layers_are_built_once(self) -> None:
        """Le lecteur redemandait toutes les couches à chaque image."""

        from cuvio.engines import subtitle_render as sr

        project = _typewriter_project()
        cue = project.subtitles[0]
        first = sr.subtitle_cue_layers(project, cue)
        self.assertGreater(len(first), 10)
        with mock.patch.object(sr, "_state_layer", side_effect=AssertionError("recalcul")):
            self.assertIs(sr.subtitle_cue_layers(project, cue), first)
            for position in range(cue.start_us, cue.end_us, 33_333):
                sr.active_subtitle_titles(project, position)
        # Un changement de style donne de nouvelles couches.
        project.subtitle_track.style.font_size_px += 4
        self.assertIsNot(sr.subtitle_cue_layers(project, cue), first)

    def test_active_layer_is_the_same_as_before(self) -> None:
        """Mêmes couches que l'export, à chaque instant."""

        from cuvio.engines import subtitle_render as sr

        project = _typewriter_project()
        for cue in project.subtitles:
            layers = sr._build_cue_layers(project, cue)  # noqa: SLF001
            for position in range(cue.start_us, cue.end_us, 20_000):
                active = sr.active_subtitle_titles(project, position)
                expected = [layer for layer in layers
                            if layer.timeline_start_us <= position < layer.timeline_end_us][:1]
                self.assertEqual([a.to_dict() for a in active if a.id == expected[0].id]
                                 if expected else [],
                                 [e.to_dict() for e in expected])

    def test_texture_key_is_remembered(self) -> None:
        from cuvio.engines import subtitle_render as sr
        from cuvio.services.title_texture_cache import shared_title_texture_cache

        project = _typewriter_project()
        layer = sr.subtitle_cue_layers(project, project.subtitles[0])[3]
        cache = shared_title_texture_cache()
        key = cache.key_for(layer, project.settings)
        with mock.patch.object(cache, "_compute_key", side_effect=AssertionError("recalcul")):
            self.assertEqual(cache.key_for(layer, project.settings), key)


class OutlineTests(unittest.TestCase):
    def test_outline_color_and_width_on_a_style_without_outline(self) -> None:
        from PySide6.QtGui import QColor

        from cuvio.ui.subtitle_style_gallery import SubtitleStyleGallery

        _app()
        project = Project()
        project.subtitle_track.style.outline_width_px = 0.0
        gallery = SubtitleStyleGallery(columns=9, thumbnail_width=100)
        gallery.set_project(project)
        self.assertEqual(gallery.outline_width_input.value(), 0)
        changes = []
        gallery.trackChangeRequested.connect(changes.append)
        with mock.patch("cuvio.ui.subtitle_style_gallery.QColorDialog.getColor",
                        return_value=QColor(255, 0, 0)):
            gallery.outline_color_button.click()
        self.assertEqual(changes[-1], {"style": {"outline_rgba": [1.0, 0.0, 0.0, 1.0],
                                                 "outline_width_px": 4.0}})
        gallery.outline_width_input.setValue(7)
        self.assertEqual(changes[-1]["style"]["outline_width_px"], 7.0)
        with mock.patch("cuvio.ui.subtitle_style_gallery.QColorDialog.getColor",
                        return_value=QColor(0, 0, 255)):
            gallery.text_color_button.click()
        self.assertEqual(changes[-1], {"style": {"fill_rgba": [0.0, 0.0, 1.0, 1.0]}})


class TranscriptionTests(unittest.TestCase):
    def test_vocabulary_hint(self) -> None:
        from cuvio.services.transcription_service import vocabulary_hint

        self.assertEqual(vocabulary_hint(" Loulou,  L'Île des souvenirs ;TikTok\n"),
                         "Loulou, L'Île des souvenirs, TikTok.")
        self.assertEqual(vocabulary_hint("  "), "")

    def test_hallucinations_are_dropped(self) -> None:
        from cuvio.services.transcription_service import is_hallucination

        self.assertTrue(is_hallucination(SimpleNamespace(
            text=" Sous-titres réalisés par la communauté d'Amara.org")))
        self.assertTrue(is_hallucination(SimpleNamespace(text="Sous-titrage ST' 501")))
        self.assertFalse(is_hallucination(SimpleNamespace(
            text="Merci d'avoir regardé !", no_speech_prob=0.05, avg_logprob=-0.2)))
        self.assertTrue(is_hallucination(SimpleNamespace(
            text="Merci d'avoir regardé !", no_speech_prob=0.7, avg_logprob=-0.2)))
        self.assertFalse(is_hallucination(SimpleNamespace(text="On a vu un film.")))

    def test_options_sent_to_whisper(self) -> None:
        import tempfile
        import wave

        import numpy as np

        from cuvio.services import transcription_service as ts

        calls = []

        class Model:
            def transcribe(self, audio, **options):
                calls.append(options)
                segments = [SimpleNamespace(text=" Sous-titrage ST' 501", start=0.0, end=1.0,
                                            words=[], avg_logprob=-0.1, no_speech_prob=0.0)]
                return iter(segments), SimpleNamespace(language="fr", duration=2.0,
                                                       language_probability=1.0)

        class Export:
            def render_audio_mix(self, _project, path, **_kwargs):
                with wave.open(str(path), "wb") as writer:
                    writer.setnchannels(1)
                    writer.setsampwidth(2)
                    writer.setframerate(16_000)
                    writer.writeframes(np.zeros(32_000, np.int16).tobytes())

            def cancel(self):
                pass

        service = ts.TranscriptionService(model_directory=Path(tempfile.mkdtemp()),
                                          export_engine=Export(),
                                          model_factory=lambda *a, **k: Model())
        service.set_profile("precise")
        service.vocabulary = "Loulou, Kingdom Hearts"
        project = Project()
        with mock.patch.object(type(project.timeline), "duration_us",
                               new_callable=mock.PropertyMock, return_value=200 * S), \
                mock.patch.object(service, "_decode", wraps=service._decode) as decode:
            cues = service.transcribe_project(project, language="fr")
        options = calls[-1]
        self.assertIn("Loulou, Kingdom Hearts.", options["hotwords"])
        self.assertEqual(options["vad_parameters"]["threshold"], 0.35)
        self.assertFalse(decode.call_args.args[3])          # « Précis » : pas de lots
        self.assertEqual(cues, [])                          # phrase inventée retirée


class WindowTests(unittest.TestCase):
    def test_three_tabs_and_speaker_choice(self) -> None:
        from cuvio.ui.subtitle_window import SubtitleWindow

        _app()
        project = Project()
        project.subtitles = [SubtitleCue(start_us=0, end_us=S, text="Bonjour", speaker="p1"),
                             SubtitleCue(start_us=S, end_us=2 * S, text="Salut", speaker="p2")]
        project.speakers = [Speaker("p1", "Clément", "#ffd84d"), Speaker("p2", "Loulou", "#7dff8a")]
        window = SubtitleWindow()
        window.set_project(project)
        # V0.13.5 : transcription et style dans le même onglet.
        self.assertEqual([window.tabs.tabText(i) for i in range(window.tabs.count())],
                         ["Transcription et style", "Texte"])
        self.assertTrue(window.tabs.widget(0).isAncestorOf(window.style_gallery))
        self.assertTrue(window.tabs.widget(1).isAncestorOf(window.table))
        self.assertTrue(window.tabs.widget(0).isAncestorOf(window.vocabulary_edit))
        # « Personne » cliquable même sans sélection, avec un message.
        window.table.clearSelection()
        self.assertTrue(window.cue_speaker_combo.isEnabled())
        requested = []
        window.cueSpeakerRequested.connect(lambda ids, sid: requested.append((ids, sid)))
        window.cue_speaker_combo.setCurrentIndex(window.cue_speaker_combo.findData("p2"))
        window.cue_speaker_combo.activated.emit(window.cue_speaker_combo.currentIndex())
        self.assertEqual(requested, [])
        self.assertIn("Choisis d’abord", window.status_label.text())
        window.table.selectRow(0)
        window.cue_speaker_combo.setCurrentIndex(window.cue_speaker_combo.findData("p2"))
        window.cue_speaker_combo.activated.emit(window.cue_speaker_combo.currentIndex())
        self.assertEqual(requested, [([project.subtitles[0].id], "p2")])

    def test_vocabulary_is_sent_with_the_request(self) -> None:
        from cuvio.ui.subtitle_window import SubtitleWindow

        _app()
        window = SubtitleWindow()
        window.set_project(Project())
        window.vocabulary_edit.setText("Loulou")
        sent = []
        window.transcriptionRequested.connect(sent.append)
        window._request_transcription()  # noqa: SLF001
        self.assertEqual(sent[0][4], "Loulou")


if __name__ == "__main__":
    unittest.main()
