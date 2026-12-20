"""V0.13.3 : qui parle ? (reconnaissance des personnes, noms, couleurs)."""

from __future__ import annotations

import itertools
import json
import os
import unittest
from pathlib import Path
from unittest import mock

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import numpy as np  # noqa: E402
from PySide6.QtWidgets import QApplication  # noqa: E402

from cuvio.core.models import Project, Speaker, SubtitleCue, SubtitleWord, TimelineClip  # noqa: E402
from cuvio.core.models.media import MediaAsset  # noqa: E402

S = 1_000_000
DATA = Path(__file__).resolve().parent / "donnees"


def _app():
    return QApplication.instance() or QApplication([])


def _cue(words, speaker: str = "", start=None, end=None) -> SubtitleCue:
    items = [SubtitleWord(text, a, b) for text, a, b in words]
    return SubtitleCue(start_us=items[0].start_us if start is None else start,
                       end_us=items[-1].end_us if end is None else end,
                       text=" ".join(text for text, _a, _b in words), words=items,
                       speaker=speaker)


class FeatureTests(unittest.TestCase):
    def test_fbank_matches_kaldi(self) -> None:
        """Mêmes valeurs que kaldi-native-fbank (réglages de sherpa-onnx)."""

        from cuvio.services.speaker_service import fbank

        rng = np.random.default_rng(3)
        x = (rng.normal(0, 0.1, 8000) + 0.3 * np.sin(np.arange(8000) * 0.07)).astype(np.float32)
        features = fbank(x)
        self.assertEqual(features.shape, (50, 80))
        np.testing.assert_allclose(features[0, :4], [-4.0109, -2.7465, -2.0768, -0.6494],
                                   atol=2e-3)
        np.testing.assert_allclose(features[25, 40:44], [-0.4805, 0.6729, 1.1542, 0.3297],
                                   atol=2e-3)
        self.assertAlmostEqual(float(features.sum()), 629.81, delta=0.5)

    def test_pieces_stop_at_pauses_sentences_and_two_seconds(self) -> None:
        from cuvio.services.speaker_service import sentence_breaks, speech_pieces

        units = [(0, 300_000), (350_000, 700_000), (750_000, 1_000_000),   # « Oui. » au 2e
                 (1_600_000, 1_900_000)] + [(2_000_000 + i * 300_000, 2_250_000 + i * 300_000)
                                            for i in range(10)]
        texts = ["Salut", "toi.", "Ça", "va"] + ["mot"] * 10
        pieces = speech_pieces(units, breaks=sentence_breaks(texts))
        self.assertEqual(pieces[0].units, [0, 1])          # fin de phrase
        self.assertEqual(pieces[1].units, [2])             # pause de 0,6 s
        self.assertTrue(all(p.duration_us <= 2_000_000 for p in pieces))
        self.assertEqual(sorted(u for p in pieces for u in p.units), list(range(len(units))))


class ClusterTests(unittest.TestCase):
    def _voices(self, sizes, seed=1):
        rng = np.random.default_rng(seed)
        centres = rng.normal(size=(len(sizes), 192))
        vectors, truth = [], []
        for label, size in enumerate(sizes):
            for _ in range(size):
                v = centres[label] + rng.normal(scale=0.35, size=192)
                vectors.append(v / np.linalg.norm(v))
                truth.append(label)
        return np.asarray(vectors), np.ones(len(truth)) * 1.5, truth

    def test_automatic_and_imposed_count(self) -> None:
        from cuvio.services.speaker_service import cluster_voices

        vectors, weights, truth = self._voices([20, 12, 8])
        labels = cluster_voices(vectors, weights)
        self.assertEqual(len(set(labels)), 3)
        self.assertEqual(list(labels), truth)              # numérotées par apparition
        self.assertEqual(len(set(cluster_voices(vectors, weights, num_speakers=2))), 2)
        self.assertEqual(len(set(cluster_voices(vectors, weights, num_speakers=4))), 4)

    def test_nearly_silent_voice_joins_the_closest(self) -> None:
        from cuvio.services.speaker_service import cluster_voices

        vectors, weights, _truth = self._voices([30, 25, 1], seed=4)
        self.assertEqual(len(set(cluster_voices(vectors, weights))), 2)


@unittest.skipUnless((DATA / "voix_3_personnes.wav").is_file(), "données absentes")
class RealVoicesTests(unittest.TestCase):
    def test_three_people_are_found(self) -> None:
        try:
            import onnxruntime  # noqa: F401
        except Exception:  # noqa: BLE001
            self.skipTest("ONNX Runtime absent")
        from cuvio.services.speaker_service import (
            diarize,
            load_wav_mono16k,
            model_path,
            sentence_breaks,
        )

        if not model_path().is_file():
            self.skipTest("modèle absent")
        truth_data = json.loads((DATA / "voix_3_personnes.json").read_text(encoding="utf-8"))
        units = [(round(a * S), round(b * S)) for u in truth_data for _w, a, b in u["words"]]
        texts = [w for u in truth_data for w, _a, _b in u["words"]]
        truth = [u["speaker"] for u in truth_data for _w in u["words"]]
        samples = load_wav_mono16k(DATA / "voix_3_personnes.wav")
        result = diarize(samples, units, breaks=sentence_breaks(texts))
        self.assertEqual(result.count, 3)
        best = max(
            sum(1 for p, t in zip(result.unit_speakers, truth) if mapping[p] == t)
            for mapping in itertools.permutations(range(3)))
        self.assertGreaterEqual(best / len(truth), 0.95)


class AssignTests(unittest.TestCase):
    def test_cue_is_cut_where_the_person_changes(self) -> None:
        from cuvio.services.speaker_assign import apply_detection, detection_units

        cues = [_cue([("Tu", 0, 200_000), ("viens ?", 250_000, 500_000),
                      ("Oui,", 900_000, 1_100_000), ("j'arrive.", 1_150_000, 1_500_000)])]
        units, _texts, owners = detection_units(cues)
        result, speakers = apply_detection(cues, owners, [0, 0, 1, 1], units, existing=[])
        self.assertEqual([c.text for c in result], ["Tu viens?", "Oui, j'arrive."])
        self.assertEqual([c.speaker for c in result], ["p1", "p2"])
        self.assertEqual(result[0].id, cues[0].id)
        self.assertEqual(result[1].start_us, 900_000)
        self.assertEqual([s.name for s in speakers], ["Personne 1", "Personne 2"])
        self.assertNotEqual(speakers[0].color, speakers[1].color)

    def test_names_survive_a_new_detection(self) -> None:
        from cuvio.services.speaker_assign import apply_detection, detection_units

        existing = [Speaker("p1", "Clément", "#ffd84d"), Speaker("p2", "Loulou", "#5ad8ff")]
        cues = [_cue([("Salut", 0, 400_000)], "p2"), _cue([("Coucou", S, 1_400_000)], "p1")]
        units, _texts, owners = detection_units(cues)
        # La nouvelle reconnaissance numérote autrement (0 = Loulou).
        result, speakers = apply_detection(cues, owners, [0, 1], units, existing=existing)
        self.assertEqual([c.speaker for c in result], ["p2", "p1"])
        self.assertEqual([s.name for s in speakers], ["Loulou", "Clément"])

    def test_colors_on_and_off_and_other_languages_follow(self) -> None:
        from cuvio.services.speaker_assign import colorized, follow_speakers

        speakers = [Speaker("p1", "A", "#ff0000")]
        cue = _cue([("Bonjour", 0, S)], "p1")
        coloured = colorized([cue], speakers, True)[0]
        self.assertEqual(coloured.look["style"]["fill_rgba"], [1.0, 0.0, 0.0, 1.0])
        self.assertNotIn("style", colorized([coloured], speakers, False)[0].look)
        translated = SubtitleCue(start_us=0, end_us=S, text="Hello")
        self.assertEqual(follow_speakers([translated], [cue])[0].speaker, "p1")

    def test_regrouping_never_mixes_two_people(self) -> None:
        from cuvio.services.transcription_service import regroup_subtitle_cues

        cues = [_cue([("Tu", 0, 200_000), ("viens ?", 250_000, 500_000)], "p1"),
                _cue([("Oui", 600_000, 800_000)], "p2")]
        result = regroup_subtitle_cues(cues, duration_us=2 * S, max_words=6)
        self.assertEqual([(c.text, c.speaker) for c in result],
                         [("Tu viens?", "p1"), ("Oui", "p2")])


class RenderTests(unittest.TestCase):
    def test_burned_subtitle_takes_the_person_colour(self) -> None:
        from cuvio.engines.subtitle_render import subtitle_title_layer
        from cuvio.services.speaker_assign import colorized

        project = Project()
        speakers = [Speaker("p1", "A", "#5ad8ff")]
        cue = colorized([_cue([("Bonjour", 0, S)], "p1")], speakers, True)[0]
        layer = subtitle_title_layer(project, cue)
        self.assertAlmostEqual(layer.style.fill_rgba[0], 0x5a / 255, places=3)
        self.assertAlmostEqual(layer.style.fill_rgba[2], 1.0, places=3)
        plain = subtitle_title_layer(project, _cue([("Bonjour", 0, S)]))
        self.assertNotEqual(plain.style.fill_rgba, layer.style.fill_rgba)


@unittest.skipUnless((DATA / "voix_3_personnes.wav").is_file(), "données absentes")
class WorkerTests(unittest.TestCase):
    def test_worker_listens_to_the_real_timeline_mix(self) -> None:
        import shutil

        if not shutil.which("ffmpeg"):
            self.skipTest("FFmpeg absent")
        try:
            import onnxruntime  # noqa: F401
        except Exception:  # noqa: BLE001
            self.skipTest("ONNX Runtime absent")
        from cuvio.controllers.speaker_controller import SpeakerWorker
        from cuvio.engines.timeline_engine import TimelineEngine
        from cuvio.services.media_library import MediaLibrary

        _app()
        project = Project()
        asset, _ = MediaLibrary().import_file(project, str(DATA / "voix_3_personnes.wav"))
        TimelineEngine(project.timeline).insert_media(asset, 0)
        truth_data = json.loads((DATA / "voix_3_personnes.json").read_text(encoding="utf-8"))
        project.subtitles = [
            _cue([(w, round(a * S), round(b * S)) for w, a, b in u["words"]])
            for u in truth_data]
        worker = SpeakerWorker(project, None)
        results, errors = [], []
        worker.detected.connect(results.append)
        worker.detectionFailed.connect(errors.append)
        worker.run()
        self.assertEqual(errors, [])
        self.assertEqual(results[0]["count"], 3)


class ControllerTests(unittest.TestCase):
    def _controller(self):
        from cuvio.controllers.app_controller import AppController

        _app()
        playback = mock.MagicMock()
        playback.timeline_position_us = 0
        controller = AppController(playback)
        project = controller.project
        project.media["m"] = MediaAsset.from_dict({
            "id": "m", "source_path": __file__, "filename": "v.mp4", "duration_us": 10 * S,
            "width": 1920, "height": 1080, "fps_numerator": 30, "fps_denominator": 1,
            "has_video": True, "has_audio": True})
        project.timeline.clips.append(TimelineClip(
            id="v", media_id="m", timeline_start_us=0, source_in_us=0, source_out_us=5 * S))
        project.subtitles = [
            _cue([("Tu", 0, 200_000), ("viens ?", 250_000, 500_000),
                  ("Oui.", 900_000, 1_100_000)]),
            _cue([("Super.", 2 * S, 2_400_000)]),
        ]
        return controller

    def _result(self, controller, labels):
        from cuvio.services.speaker_assign import detection_units

        cues = sorted(controller.project.subtitles, key=lambda c: c.start_us)
        units, _texts, owners = detection_units(cues)
        return {"cues": cues, "units": units, "owners": owners, "labels": labels, "count": 2}

    def test_detection_rename_merge_colours_in_single_undos(self) -> None:
        controller = self._controller()
        project = controller.project
        # V1.11.0 : sans les dialogues à tirets (testés dans test_v1110), qui réuniraient
        # ici les deux répliques courtes.
        project.subtitle_track.dialogue_dashes = False
        self.assertTrue(controller.can_detect_speakers()[0])
        self.assertTrue(controller.apply_speaker_detection(self._result(controller, [0, 0, 1, 0])))
        self.assertEqual(len(project.subtitles), 3)
        self.assertEqual([s.name for s in project.speakers], ["Personne 1", "Personne 2"])
        controller.rename_speaker("p1", "Clément")
        self.assertEqual(controller.project.speakers[0].name, "Clément")
        controller.set_speaker_colors_enabled(True)
        fills = {c.speaker: c.look["style"]["fill_rgba"] for c in controller.project.subtitles}
        self.assertNotEqual(fills["p1"], fills["p2"])
        controller.merge_speakers("p2", "p1")
        self.assertEqual({c.speaker for c in controller.project.subtitles}, {"p1"})
        self.assertEqual([s.id for s in controller.project.speakers], ["p1"])
        # Sauvegarde : personnes et réglage conservés.
        data = controller.project.to_dict()
        self.assertIn("speakers_v1", data["required_features"])
        again = Project.from_dict(data)
        self.assertEqual(again.speakers[0].name, "Clément")
        self.assertTrue(again.subtitle_speaker_colors)
        for _ in range(4):
            controller.undo()
        self.assertEqual(controller.project.speakers, [])
        self.assertEqual(len(controller.project.subtitles), 2)

    def test_changed_subtitles_refuse_an_old_result(self) -> None:
        controller = self._controller()
        result = self._result(controller, [0, 0, 1, 0])
        errors = []
        controller.errorOccurred.connect(errors.append)
        controller.project.subtitles = controller.project.subtitles[:1]
        self.assertFalse(controller.apply_speaker_detection(result))
        self.assertTrue(errors)

    def test_new_person_for_selected_cues_then_forget(self) -> None:
        controller = self._controller()
        cue_id = controller.project.subtitles[1].id
        controller.set_cues_speaker([cue_id], "+")
        self.assertEqual(controller.project.subtitles[1].speaker, "p1")
        self.assertEqual(controller.project.speakers[0].name, "Personne 1")
        controller.forget_speakers()
        self.assertEqual(controller.project.speakers, [])
        self.assertFalse(any(c.speaker for c in controller.project.subtitles))


class WindowTests(unittest.TestCase):
    def _project(self) -> Project:
        project = Project()
        project.speakers = [Speaker("p1", "Clément", "#ffd84d"), Speaker("p2", "Loulou", "#5ad8ff")]
        project.subtitles = [_cue([("Salut", 0, 400_000)], "p1"),
                             _cue([("Coucou.", S, 1_400_000)], "p2")]
        return project

    def test_subtitle_window_shows_and_changes_people(self) -> None:
        from cuvio.ui.subtitle_window import SubtitleWindow

        _app()
        window = SubtitleWindow()
        window.set_project(self._project())
        self.assertEqual(window.table.item(0, 3).text(), "Clément")
        self.assertEqual(window.table.item(1, 4).text(), "Coucou.")
        emitted = []
        window.cueSpeakerRequested.connect(lambda ids, s: emitted.append((list(ids), s)))
        window.table.selectRow(0)
        combo = window.cue_speaker_combo
        self.assertTrue(combo.isEnabled())
        combo.setCurrentIndex(combo.findData("p2"))
        combo.activated.emit(combo.currentIndex())
        self.assertEqual(emitted, [([window._cues[0].id], "p2")])  # noqa: SLF001

    def test_speakers_dialog_lists_people(self) -> None:
        from cuvio.ui.speakers_dialog import SpeakersDialog

        _app()
        dialog = SpeakersDialog()
        dialog.set_project(self._project())
        self.assertEqual(dialog.table.rowCount(), 2)
        self.assertEqual(dialog.table.cellWidget(1, 1).text(), "Loulou")
        renamed = []
        dialog.renameRequested.connect(lambda i, n: renamed.append((i, n)))
        field = dialog.table.cellWidget(0, 1)
        field.setText("Clem")
        field.editingFinished.emit()
        self.assertEqual(renamed, [("p1", "Clem")])

    def test_text_window_names_people_and_strikes_one(self) -> None:
        from cuvio.ui.text_edit_window import TextEditWindow

        _app()
        window = TextEditWindow()
        project = self._project()
        project.subtitle_language = "fr"
        window.set_project(project)
        self.assertIn("Clément : Salut", window.text.toPlainText())
        self.assertIn("Loulou : Coucou.", window.text.toPlainText())
        combo = window.speaker_combo
        combo.setCurrentIndex(combo.findData("p2"))
        combo.activated.emit(combo.currentIndex())
        self.assertEqual(len(window.ranges()), 1)


if __name__ == "__main__":
    unittest.main()
