"""V0.10.3 : portée « clips entiers », choix de la musique, suivi du tempo,
zoom alterné sur les temps, règle fixe, Ambiance et Humour."""

from __future__ import annotations

import os
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import numpy as np

from cuvio.core.effect_recipes import RECIPES
from cuvio.core.models import TimelineClip

S = 1_000_000


def _ffmpeg() -> str | None:
    try:
        from cuvio.infrastructure.ffmpeg_tools import FFmpegTools

        return FFmpegTools.locate().ffmpeg
    except Exception:  # noqa: BLE001
        return shutil.which("ffmpeg")


def _kicks(ffmpeg: str, path: Path, period: float, first: float, seconds: int = 20) -> None:
    expr = (f"0.9*sin(2*PI*(50+90*exp(-mod(t-{first},{period})*30))*mod(t-{first},{period}))"
            f"*exp(-mod(t-{first},{period})*14)*gte(t,{first})+0.02*sin(2*PI*220*t)")
    subprocess.run([ffmpeg, "-v", "error", "-y", "-f", "lavfi", "-i",
                    f"aevalsrc='{expr}':s=44100:d={seconds}", str(path)], check=True)


class _Base(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        from PySide6.QtWidgets import QApplication

        cls.app = QApplication.instance() or QApplication([])
        cls.ffmpeg = _ffmpeg()
        if not cls.ffmpeg:
            raise unittest.SkipTest("FFmpeg introuvable")
        cls.folder = tempfile.TemporaryDirectory()
        cls.env = mock.patch.dict(os.environ, {"LOCALAPPDATA": cls.folder.name})
        cls.env.start()

    @classmethod
    def tearDownClass(cls) -> None:
        cls.env.stop()
        cls.folder.cleanup()

    def controller(self, clips: list[tuple[int, int]], position_us: int):
        from cuvio.controllers.app_controller import AppController
        from cuvio.core.models.media import MediaAsset

        playback = mock.MagicMock()
        playback.timeline_position_us = position_us
        controller = AppController(playback)
        controller.project.media["m"] = MediaAsset.from_dict({
            "id": "m", "source_path": str(Path(self.folder.name) / "v.mp4"),
            "filename": "v.mp4", "duration_us": 60 * S, "width": 1920, "height": 1080,
            "fps_numerator": 30, "fps_denominator": 1, "has_video": True, "has_audio": False,
        })
        settings = controller.project.settings
        settings.fps_numerator, settings.fps_denominator = 30, 1
        for index, (start, end) in enumerate(clips):
            controller.project.timeline.clips.append(TimelineClip(
                id=f"c{index}", media_id="m", timeline_start_us=start,
                source_in_us=start, source_out_us=end))
        controller._attach_project()
        return controller

    def add_music(self, controller, name: str, period: float, first: float, track_index=0):
        from cuvio.infrastructure.ffprobe_service import FFprobeService

        path = Path(self.folder.name) / f"{name}.wav"
        if not path.exists():
            _kicks(self.ffmpeg, path, period, first)
        media = FFprobeService().probe(path)
        controller.project.media[media.id] = media
        timeline = controller.project.timeline
        while len(timeline.audio_track_ids) <= track_index:
            controller.timeline_engine.add_audio_track()
        controller.project.timeline.clips.append(TimelineClip(
            id=name, media_id=media.id, timeline_start_us=0, source_in_us=0,
            source_out_us=20 * S, track=timeline.audio_track_ids[track_index]))
        controller._attach_project()


class ScopeTests(_Base):
    def test_whole_selected_clips(self) -> None:
        c = self.controller([(0, 2 * S), (2 * S, 5 * S), (5 * S, 6 * S)], 4 * S)
        self.assertTrue(c.apply_effect_recipe("zoom_progressif", ["c0", "c2"], scope="clips"))
        clips = {cl.id: cl for cl in c.project.timeline.clips}
        for name in ("c0", "c2"):
            points = clips[name].keyframes_for("scale_percent")
            self.assertEqual(points[0].time_us, 0, name)
            self.assertEqual(points[-1].time_us, clips[name].duration_us, name)
            self.assertAlmostEqual(points[-1].value, 115.0)
        self.assertEqual(clips["c1"].keyframes_for("scale_percent"), [])
        steps = len(c.history._undo)
        c.undo()
        self.assertEqual(len(c.history._undo), steps - 1)
        self.assertTrue(all(not cl.property_keyframes for cl in c.project.timeline.clips))

    def test_whole_clip_ignores_playhead_and_does_not_spill(self) -> None:
        c = self.controller([(0, 3 * S), (3 * S, 6 * S)], 2_900_000)
        self.assertTrue(c.apply_effect_recipe("glitch", ["c1"], scope="clips"))
        clips = {cl.id: cl for cl in c.project.timeline.clips}
        self.assertEqual(clips["c0"].effects, [])
        self.assertEqual(len(clips["c1"].effects), 3)
        sound = [cl for cl in c.project.timeline.clips if cl.id not in clips or cl.track >= 2]
        self.assertTrue(any(s.timeline_start_us == 3 * S for s in sound))


class MusicTests(_Base):
    def _peaks(self, c) -> list[int]:
        peaks = []
        for clip in c.project.timeline.clips:
            if clip.id.startswith("c"):
                peaks += [clip.timeline_start_us + k.time_us
                          for k in clip.keyframes_for("scale_percent") if k.value > 100.5]
        return sorted(set(peaks))

    def test_selected_music_wins(self) -> None:
        c = self.controller([(0, 20 * S)], 0)
        self.add_music(c, "rapide", 0.5, 0.25, 0)       # 120 BPM, piste A1
        self.add_music(c, "lente", 0.75, 0.4, 1)        # 80 BPM, piste A2
        self.assertTrue(c.apply_effect_recipe(
            "battements_musique", ["c0", "lente"], scope="clips", duration_us=8 * S))
        gaps = np.diff(self._peaks(c))
        self.assertAlmostEqual(float(np.median(gaps)), 750_000, delta=40_000)
        c.undo()
        self.assertTrue(c.apply_effect_recipe(
            "battements_musique", ["c0", "rapide"], scope="clips", duration_us=8 * S))
        self.assertAlmostEqual(float(np.median(np.diff(self._peaks(c)))), 500_000, delta=40_000)

    def test_alternating_on_beats(self) -> None:
        c = self.controller([(0, 20 * S)], 2 * S)
        self.add_music(c, "rapide", 0.5, 0.25, 0)
        # Effet « durable » : depuis le début du clip sélectionné, sur 4 s.
        self.assertTrue(c.apply_effect_recipe("alterne_temps", ["c0"], duration_us=4 * S))
        clip = c.project.timeline.clips[0]
        values = [round(clip.property_value_at("scale_percent", 250_000 + 500_000 * i + 100_000))
                  for i in range(7)]
        self.assertEqual(values, [115, 100, 115, 100, 115, 100, 115])
        self.assertAlmostEqual(clip.property_value_at("scale_percent", 100_000), 100.0)
        self.assertAlmostEqual(clip.property_value_at("scale_percent", 4_400_000), 100.0)

    def test_music_selected_alone_is_not_zoomed(self) -> None:
        # V0.10.5 : la musique sélectionnée avec le clip ne reçoit pas le zoom.
        c = self.controller([(0, 20 * S)], 2 * S)
        self.add_music(c, "rapide", 0.5, 0.25, 0)
        self.assertTrue(c.apply_effect_recipe("battements_musique", ["rapide", "c0"]))
        music = next(cl for cl in c.project.timeline.clips if cl.id == "rapide")
        self.assertEqual(music.property_keyframes, {})
        self.assertTrue(c.project.timeline.clips[0].keyframes_for("scale_percent"))


class TrackerTests(unittest.TestCase):
    def test_tracker_handles_syncopation_and_no_kick(self) -> None:
        from cuvio.services.beat_detection import SAMPLE_RATE as SR
        from cuvio.services.beat_detection import track_beats

        rng = np.random.default_rng(5)

        def groove(bpm: float, kick: bool) -> tuple[np.ndarray, np.ndarray]:
            y = 0.01 * rng.standard_normal(15 * SR)
            beat = 60 / bpm
            truth = np.arange(0.31, 15, beat)
            k = np.arange(int(0.2 * SR)) / SR
            kick_sig = 0.8 * np.sin(2 * np.pi * (45 + 70 * np.exp(-k * 35)) * k) * np.exp(-k * 10)
            chord = lambda f: 0.3 * np.sin(2 * np.pi * f * k) * np.exp(-k * 4)  # noqa: E731
            for i, b in enumerate(truth):
                n = int(b * SR)
                sig = kick_sig if (kick and i % 2 == 0) else chord([220, 262, 330, 196][i % 4])
                m = min(sig.size, y.size - n)
                if m > 0:
                    y[n:n + m] += sig[:m]
                if kick and i % 4 == 2:
                    h = int((b + beat / 2) * SR)
                    m = min(kick_sig.size, y.size - h)
                    if m > 0:
                        y[h:h + m] += kick_sig[:m]
            return y.astype(np.float32), truth

        for bpm, kick in ((140, True), (96, True), (110, False)):
            y, truth = groove(bpm, kick)
            found = np.array(track_beats(y))
            hits = sum(np.min(np.abs(found - b)) < 0.05 for b in truth)
            self.assertGreaterEqual(hits, len(truth) - 1, (bpm, kick))
            self.assertLessEqual(len(found), len(truth) + 1, (bpm, kick))


class CatalogTests(_Base):
    def test_new_families_apply_and_undo(self) -> None:
        for key in ("vhs", "flashback", "sous_leau", "cinema", "moment_gene", "cest_moi"):
            with self.subTest(recipe=key):
                c = self.controller([(0, 10 * S)], 3 * S)
                original = c.project.to_dict()["timeline"]
                self.assertTrue(c.apply_effect_recipe(key, ["c0"]))
                recipe = RECIPES[key]
                sounds = [cl for cl in c.project.timeline.clips if cl.track >= 2]
                self.assertEqual(len(sounds), 1 if recipe.sound else 0)
                c.undo()
                self.assertEqual(c.project.to_dict()["timeline"], original)


class RulerTests(unittest.TestCase):
    def test_ruler_stays_visible_when_tracks_scroll(self) -> None:
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        from PySide6.QtWidgets import QApplication

        app = QApplication.instance() or QApplication([])
        from cuvio.core.models import Project
        from cuvio.engines.timeline_engine import TimelineEngine
        from cuvio.ui.timeline_view import TimelineView

        project = Project()
        engine = TimelineEngine(project.timeline)
        from cuvio.core.exceptions import TimelineError

        for add in (engine.add_video_track, engine.add_audio_track):
            for _ in range(6):
                try:
                    add()
                except TimelineError:
                    break
        view = TimelineView()
        view.resize(800, 260)
        view.show()
        view.set_project(project)
        app.processEvents()
        bar = view.verticalScrollBar()
        self.assertGreater(bar.maximum(), 100)
        bar.setValue(bar.maximum())
        app.processEvents()
        image = view.viewport().grab().toImage()
        band = image.pixelColor(400, 5)
        self.assertEqual(band.name(), "#1d1a28")
        # Un clic dans la règle (haut de la vue) déplace la tête de lecture.
        self.assertLess(view._ruler_top() - view.mapToScene(0, 0).y(), 1)
        view.close()


if __name__ == "__main__":
    unittest.main()


class AlternatePercentTests(MusicTests):
    def test_alternating_on_beats_with_chosen_percent(self) -> None:
        c = self.controller([(0, 20 * S)], 2 * S)
        self.add_music(c, "rapide", 0.5, 0.25, 0)
        self.assertTrue(c.apply_effect_recipe(
            "alterne_temps", ["c0"], duration_us=4 * S, zoom_percent=130,
            intensity="fort"))
        clip = c.project.timeline.clips[0]
        self.assertEqual(round(clip.property_value_at("scale_percent", 350_000)), 130)
        self.assertEqual(round(clip.property_value_at("scale_percent", 850_000)), 100)
