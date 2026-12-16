"""V0.10.2 : effets à travers les coupes, son coupé, dézoom, temps forts,
zoom alterné, recopie des effets, onglet Transitions."""

from __future__ import annotations

import os
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import numpy as np

from cuvio.core.models import TimelineClip

S = 1_000_000


def _ffmpeg() -> str | None:
    try:
        from cuvio.infrastructure.ffmpeg_tools import FFmpegTools

        return FFmpegTools.locate().ffmpeg
    except Exception:  # noqa: BLE001
        return shutil.which("ffmpeg")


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


class AcrossCutsTests(_Base):
    def test_effect_continues_on_the_next_clips(self) -> None:
        c = self.controller([(0, 3_300_000), (3_300_000, 3_600_000), (3_600_000, 10 * S)], 3 * S)
        # Sans sélection : l'effet suit le montage (V0.10.2).
        self.assertTrue(c.apply_effect_recipe("dun_dun_dun", []))
        clips = {cl.id: cl for cl in c.project.timeline.clips}
        for name in ("c0", "c1", "c2"):
            self.assertTrue(clips[name].keyframes_for("scale_percent"), name)
            self.assertEqual([e.kind for e in clips[name].effects], ["vignette"])
        # Même zoom de part et d'autre des coupes.
        for left, right in (("c0", "c1"), ("c1", "c2")):
            cut = clips[right].timeline_start_us
            self.assertAlmostEqual(
                clips[left].property_value_at("scale_percent", cut),
                clips[right].property_value_at("scale_percent", cut), places=3)
        # Troisième coup (+0,9 s = 3,9 s) : 145 % sur le dernier clip.
        self.assertAlmostEqual(clips["c2"].property_value_at("scale_percent", 3_900_000), 145.0)
        self.assertAlmostEqual(clips["c0"].property_value_at("scale_percent", 3_100_000), 112.0)
        c.undo()
        self.assertTrue(all(not cl.effects for cl in c.project.timeline.clips))

    def test_selected_clip_keeps_the_effect(self) -> None:
        # V0.10.5 : clip sélectionné → l'effet ne déborde pas sur les suivants.
        c = self.controller([(0, 3_300_000), (3_300_000, 10 * S)], 3 * S)
        self.assertTrue(c.apply_effect_recipe("dun_dun_dun", ["c0"]))
        clips = {cl.id: cl for cl in c.project.timeline.clips}
        self.assertTrue(clips["c0"].effects)
        self.assertEqual(clips["c1"].effects, [])
        sound = [cl for cl in c.project.timeline.clips if cl.id not in ("c0", "c1")][0]
        self.assertLessEqual(sound.timeline_end_us, 3_300_000 + 1)

    def test_sound_stops_with_the_last_clip(self) -> None:
        c = self.controller([(0, 3_500_000)], 3 * S)
        self.assertTrue(c.apply_effect_recipe("dun_dun_dun", ["c0"]))
        sound = [cl for cl in c.project.timeline.clips if cl.id != "c0"][0]
        self.assertEqual(sound.timeline_start_us, 3 * S)
        self.assertLessEqual(sound.timeline_end_us, 3_500_000 + 1)
        self.assertGreater(sound.audio_fade_out_us, 0)

    def test_dun_sound_is_short(self) -> None:
        from cuvio.services.sfx_library import SOUNDS

        self.assertLessEqual(SOUNDS["dun_dun_dun"].duration, 2.0)


class DezoomTests(_Base):
    def test_slow_zoom_in_then_snap_out(self) -> None:
        c = self.controller([(0, 10 * S)], 2 * S)
        self.assertTrue(c.apply_effect_recipe("dezoom", ["c0"]))
        clip = c.project.timeline.clips[0]
        value = lambda t: clip.property_value_at("scale_percent", t)  # noqa: E731
        self.assertAlmostEqual(value(2 * S), 100.0)
        self.assertLess(value(2_500_000), value(3_500_000))
        self.assertAlmostEqual(value(4 * S - 1), 135.0, places=1)
        self.assertAlmostEqual(value(4 * S + 33_334), 100.0)
        sound = [cl for cl in c.project.timeline.clips if cl.id != "c0"][0]
        self.assertEqual(sound.timeline_start_us, 3_600_000)


class BeatTests(_Base):
    def test_pulses_land_on_the_music_beats(self) -> None:
        from cuvio.infrastructure.ffprobe_service import FFprobeService

        music = Path(self.folder.name) / "musique.wav"
        # Grosse caisse toutes les 0,5 s (120 BPM), premier coup à 0,25 s.
        subprocess.run(
            [self.ffmpeg, "-v", "error", "-y", "-f", "lavfi", "-i",
             "aevalsrc='0.9*sin(2*PI*(50+90*exp(-mod(t-0.25,0.5)*30))*mod(t-0.25,0.5))"
             "*exp(-mod(t-0.25,0.5)*14)*gte(t,0.25)+0.02*sin(2*PI*220*t)':s=44100:d=12",
             str(music)], check=True)
        c = self.controller([(0, 6 * S), (6 * S, 12 * S)], 1 * S)
        media = FFprobeService().probe(music)
        c.project.media[media.id] = media
        track = c.project.timeline.audio_track_ids[0]
        c.project.timeline.clips.append(TimelineClip(
            id="music", media_id=media.id, timeline_start_us=0, source_in_us=0,
            source_out_us=12 * S, track=track))
        c._attach_project()
        # Effet « durable » (V0.10.5) : chaque clip sélectionné, en entier.
        self.assertTrue(c.apply_effect_recipe("battements_musique", ["c0", "c1"]))
        peaks = []
        for clip in c.project.timeline.clips:
            if clip.id in ("c0", "c1"):
                peaks += [clip.timeline_start_us + k.time_us
                          for k in clip.keyframes_for("scale_percent") if k.value > 100.5]
        peaks = sorted(set(peaks))
        truth = [250_000 + 500_000 * i for i in range(30) if 250_000 + 500_000 * i < 11_500_000]
        self.assertGreaterEqual(len(peaks), len(truth) - 1)
        for beat in truth[:-1]:
            self.assertLessEqual(min(abs(p - beat) for p in peaks), 34_000, beat)

    def test_detector_on_synthetic_kicks(self) -> None:
        from cuvio.services.beat_detection import SAMPLE_RATE, detect_beats

        t = np.arange(10 * SAMPLE_RATE) / SAMPLE_RATE
        y = 0.03 * np.random.default_rng(3).standard_normal(t.size)
        truth = np.arange(0.1, 10, 60 / 128)
        for beat in truth:
            n = int(beat * SAMPLE_RATE)
            k = np.arange(int(0.2 * SAMPLE_RATE))
            y[n:n + k.size] += (np.sin(2 * np.pi * 60 * k / SAMPLE_RATE)
                                * np.exp(-k / SAMPLE_RATE * 15))[: max(0, y.size - n)]
        found = np.array(detect_beats(y.astype(np.float32)))
        hits = sum(np.min(np.abs(found - b)) < 0.03 for b in truth)
        self.assertGreaterEqual(hits, len(truth) - 1)
        self.assertLessEqual(len(found), len(truth) + 1)


class QuickActionsTests(_Base):
    def test_alternating_zoom_is_idempotent(self) -> None:
        c = self.controller([(0, S), (S, 2 * S), (2 * S, 3 * S), (3 * S, 4 * S)], 500_000)
        self.assertTrue(c.apply_alternating_zoom())
        scales = [cl.scale_percent for cl in c.project.timeline.clips]
        self.assertEqual(scales, [100.0, 115.0, 100.0, 115.0])
        c.apply_alternating_zoom()
        self.assertEqual([cl.scale_percent for cl in c.project.timeline.clips], scales)
        steps = len(c.history._undo)
        c.undo()
        self.assertEqual(len(c.history._undo), steps - 1)

    def test_copy_effects_to_the_track(self) -> None:
        from cuvio.core.keyframes import PropertyKeyframe

        c = self.controller([(0, 2 * S), (2 * S, 3 * S), (3 * S, 6 * S)], 500_000)
        c.add_clip_effect(["c0"], "noir_blanc")
        c.add_clip_effect(["c0"], "vignette")
        c.add_clip_effect(["c2"], "pixels")
        source = c.project.timeline.clips[0]
        vignette = source.effects[1]
        source.property_keyframes[vignette.property_name] = [
            PropertyKeyframe(0, 0.0, "linear"), PropertyKeyframe(1_500_000, 80.0, "linear")]
        self.assertTrue(c.copy_effects_to_clips("c0"))
        for clip in c.project.timeline.clips[1:]:
            self.assertEqual([e.kind for e in clip.effects], ["noir_blanc", "vignette"])
        short = c.project.timeline.clips[1]
        points = short.keyframes_for(short.effects[1].property_name)
        self.assertEqual([p.time_us for p in points], [0])
        long = c.project.timeline.clips[2]
        self.assertEqual(
            [p.time_us for p in long.keyframes_for(long.effects[1].property_name)],
            [0, 1_500_000])
        c.undo()
        self.assertEqual([e.kind for e in c.project.timeline.clips[2].effects], ["pixels"])


class TransitionsTabTests(unittest.TestCase):
    def test_transitions_have_their_own_tab(self) -> None:
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        from PySide6.QtWidgets import QApplication

        QApplication.instance() or QApplication([])
        from cuvio.ui.clip_inspector_widget import ClipInspectorWidget

        widget = ClipInspectorWidget()
        index = widget.transitions_tab_index
        self.assertEqual(widget.tabs.tabText(index), "Transitions")
        self.assertIs(widget.tabs.widget(index), widget.transitions_page)
        self.assertTrue(widget.transitions_page.isAncestorOf(widget.transition_library))
        self.assertFalse(widget.effects_page.isAncestorOf(widget.transition_library))


if __name__ == "__main__":
    unittest.main()
