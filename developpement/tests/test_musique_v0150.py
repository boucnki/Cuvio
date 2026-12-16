"""V0.15.0 : montage calé sur la musique."""

from __future__ import annotations

import os
import subprocess
import tempfile
import unittest
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import numpy as np  # noqa: E402

from cuvio.core.models import MediaAsset, Project  # noqa: E402
from cuvio.core.timecode import frame_index_at, frame_start_us  # noqa: E402
from cuvio.services.beat_detection import SAMPLE_RATE  # noqa: E402
from cuvio.services.music_edit import (  # noqa: E402
    MusicAnalysis, PlannedShot, RushAnalysis, assign_shots, best_part, footage_advice,
    image_rush, music_from_samples, plan_music_edit, rush_from_frames, shot_lengths,
)

from test_registre_commandes_v0140 import _WindowCase  # noqa: E402

S = 1_000_000


def _music(seconds: float = 90.0, calm_until: float = 30.0, period: float = 0.5) -> np.ndarray:
    """Coups de grosse caisse réguliers ; calme puis fort (refrain)."""

    rng = np.random.default_rng(3)
    size = int(seconds * SAMPLE_RATE)
    signal = (0.02 * rng.standard_normal(size)).astype(np.float32)
    hit = int(0.05 * SAMPLE_RATE)
    envelope = np.sin(2 * np.pi * 60 * np.arange(hit) / SAMPLE_RATE) * np.exp(-np.arange(hit) / 400)
    for beat in np.arange(0.0, seconds, period):
        index = int(beat * SAMPLE_RATE)
        amplitude = 0.3 if beat < calm_until else 0.9
        signal[index:index + hit] += (amplitude * envelope[: size - index]).astype(np.float32)
    loud = int(calm_until * SAMPLE_RATE)
    signal[loud:] += (0.3 * rng.standard_normal(size - loud)).astype(np.float32)
    return signal


def _frames(seconds: float, *, seed: int = 0, still_until: float = 0.0) -> np.ndarray:
    rng = np.random.default_rng(seed)
    count = int(seconds * 4)
    base = np.clip(np.linspace(20, 200, 96)[None, None, :] + np.zeros((count, 96, 96)), 0, 255)
    noise = rng.random((count, 96, 96)) * 70
    frames = base + noise
    frames[: int(still_until * 4)] = base[: int(still_until * 4)] + noise[0] * 0.2
    return frames.astype(np.uint8)


class MusicAnalysisTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.music = music_from_samples(_music())

    def test_tempo_beats_and_energy(self) -> None:
        music = self.music
        self.assertAlmostEqual(music.bpm, 120, delta=4)
        self.assertGreater(len(music.beats), 150)
        self.assertLess(music.energy_at(10.0), 0.3)       # couplet calme
        self.assertGreater(music.energy_at(60.0), 0.7)    # refrain fort
        self.assertIn(music.downbeat_phase, range(4))

    def test_silence_gives_a_regular_grid(self) -> None:
        music = music_from_samples(np.zeros(SAMPLE_RATE * 10, np.float32))
        self.assertGreater(len(music.beats), 10)
        self.assertEqual(music.bpm, 120.0)

    def test_fast_loud_parts_get_short_shots_and_calm_parts_long_ones(self) -> None:
        shots = shot_lengths(self.music, 0.0, self.music.duration_s, "auto")
        calm = [b - a for a, b in shots if b <= 28]
        loud = [b - a for a, b in shots if a >= 35]
        self.assertGreater(np.mean(calm), 2.5 * np.mean(loud))
        # Les coupes tombent sur des temps.
        beats = np.asarray(self.music.beats)
        for a, _b in shots[1:]:
            self.assertLess(float(np.min(np.abs(beats - a))), 1e-6)
        # Plans contigus, sans trou.
        for (_a, b), (c, _d) in zip(shots, shots[1:]):
            self.assertAlmostEqual(b, c)

    def test_pace_changes_the_number_of_shots(self) -> None:
        counts = {
            pace: len(shot_lengths(self.music, 0.0, self.music.duration_s, pace))
            for pace in ("calme", "auto", "energique")
        }
        self.assertLess(counts["calme"], counts["auto"])
        self.assertLess(counts["auto"], counts["energique"])

    def test_best_part_is_the_loud_one_on_a_bar(self) -> None:
        start, end = best_part(self.music, 30.0)
        self.assertGreaterEqual(start, 28.0)
        self.assertAlmostEqual(end - start, 30.0, delta=1.0)
        index = self.music.beats.index(start)
        self.assertTrue(self.music.is_downbeat(index))

    def test_footage_advice(self) -> None:
        self.assertEqual(footage_advice(100.0), (140, 300))


class RushAnalysisTests(unittest.TestCase):
    def test_edges_are_trimmed_and_dark_parts_dropped(self) -> None:
        frames = _frames(20.0)
        frames[40:60] = 3                                   # 10 s → 15 s : noir
        rush = rush_from_frames("r", "r.mp4", 20.0, frames)
        self.assertGreaterEqual(rush.segments[0][0], 0.39)
        self.assertLessEqual(rush.segments[-1][1], 19.61)
        for start, end in rush.segments:
            self.assertFalse(start < 14.5 and end > 10.5, (start, end))
        self.assertLess(rush.usable_s, 15.0)

    def test_a_cut_inside_a_rush_splits_its_passages(self) -> None:
        frames = _frames(16.0)
        frames[32:] = 255 - frames[32:]                     # nouveau plan à 8 s
        rush = rush_from_frames("r", "r.mp4", 16.0, frames)
        self.assertGreaterEqual(len(rush.segments), 2)
        self.assertTrue(any(abs(end - 7.9) < 0.3 for _s, end in rush.segments))

    def test_photos_are_short_still_passages(self) -> None:
        rush = image_rush("p", "photo.jpg")
        self.assertTrue(rush.is_image)
        self.assertEqual(rush.segments, [(0.0, 6.0)])


class AssignmentTests(unittest.TestCase):
    def test_no_passage_twice_and_neighbours_from_different_rushes(self) -> None:
        rushes = [rush_from_frames(f"r{i}", f"r{i}.mp4", 30.0, _frames(30.0, seed=i)) for i in range(3)]
        shots = [PlannedShot(i * 1.0, i * 1.0 + 1.0, 0.5) for i in range(30)]
        self.assertEqual(assign_shots(shots, rushes), 0)
        for a, b in zip(shots, shots[1:]):
            self.assertNotEqual(a.media_id, b.media_id)
        for rush in rushes:
            spans = sorted((s.source_in_s, s.source_in_s + s.duration_s) for s in shots
                           if s.media_id == rush.media_id)
            for (_x, end), (start, _y) in zip(spans, spans[1:]):
                self.assertLessEqual(end, start + 1e-6)
            for start, end in spans:
                self.assertTrue(any(a - 1e-6 <= start and end <= b + 1e-6 for a, b in rush.segments))

    def test_energetic_shots_get_moving_passages(self) -> None:
        moving = rush_from_frames("move", "m.mp4", 20.0, _frames(20.0, seed=1))
        still = rush_from_frames("still", "s.mp4", 20.0, _frames(20.0, seed=2, still_until=20.0))
        shots = [PlannedShot(0, 1, 1.0), PlannedShot(1, 3, 0.0)]
        assign_shots(shots, [moving, still])
        self.assertEqual(shots[0].media_id, "move")
        self.assertEqual(shots[1].media_id, "still")


class PlanTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.music = music_from_samples(_music())

    def test_short_footage_uses_only_part_of_the_music(self) -> None:
        rushes = [rush_from_frames(f"r{i}", f"r{i}.mp4", 20.0, _frames(20.0, seed=i)) for i in range(3)]
        plan = plan_music_edit(self.music, rushes)
        self.assertTrue(plan.partial)
        self.assertLess(plan.duration_s, plan.footage_s)
        self.assertEqual(plan.reused, 0)
        self.assertGreater(plan.music_start_s, 25.0)       # la partie forte
        self.assertIn("Partie de la musique", plan.summary())
        self.assertEqual((plan.min_footage_s, plan.ideal_footage_s), footage_advice(90.0))

    def test_whole_music_on_request_repeats_passages(self) -> None:
        rushes = [rush_from_frames("r", "r.mp4", 20.0, _frames(20.0))]
        plan = plan_music_edit(self.music, rushes, whole_music=True)
        self.assertFalse(plan.partial)
        self.assertGreater(plan.reused, 0)
        self.assertTrue(plan.warnings)
        self.assertAlmostEqual(plan.shots[-1].end_s, self.music.duration_s, delta=0.01)

    def test_enough_footage_covers_the_whole_music(self) -> None:
        rushes = [rush_from_frames(f"r{i}", f"r{i}.mp4", 80.0, _frames(80.0, seed=i)) for i in range(4)]
        plan = plan_music_edit(self.music, rushes)
        self.assertFalse(plan.partial)
        self.assertEqual(plan.reused, 0)
        self.assertEqual(plan.warnings, [])


def _ffmpeg() -> str | None:
    from cuvio.infrastructure.ffmpeg_tools import FFmpegTools

    try:
        return FFmpegTools.locate().ffmpeg
    except Exception:  # noqa: BLE001
        return None


class WindowMusicEditTests(_WindowCase):
    @classmethod
    def setUpClass(cls) -> None:
        super().setUpClass()
        ffmpeg = _ffmpeg()
        if not ffmpeg:
            raise unittest.SkipTest("FFmpeg absent")
        cls.folder = Path(tempfile.mkdtemp(prefix="cdmus-"))
        run = lambda *args: subprocess.run([ffmpeg, "-v", "error", "-y", *args], check=True)  # noqa: E731
        run("-f", "lavfi", "-i",
            "aevalsrc='0.6*sin(2*PI*55*t)*exp(-25*mod(t,0.5))':s=44100:d=24",
            "-c:a", "pcm_s16le", str(cls.folder / "musique.wav"))
        run("-f", "lavfi", "-i", "testsrc2=s=320x568:r=30:d=8", "-f", "lavfi", "-i", "sine=f=300:d=8",
            "-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv420p", "-c:a", "aac",
            "-shortest", str(cls.folder / "rushA.mp4"))
        run("-f", "lavfi", "-i", "testsrc=s=320x568:r=30:d=8", "-c:v", "libx264", "-preset",
            "ultrafast", "-pix_fmt", "yuv420p", str(cls.folder / "rushB.mp4"))

    def setUp(self) -> None:
        super().setUp()
        controller = self.window.controller
        controller.project = Project()
        controller.project_path = None
        controller.timeline_engine.timeline = controller.project.timeline
        controller.history.clear()
        self.window.playback.set_project(controller.project)
        controller._emit_full_project()
        controller.import_media([str(self.folder / n) for n in ("musique.wav", "rushA.mp4", "rushB.mp4")])

    def tearDown(self) -> None:
        self.window.controller.history.clear()
        self.window.controller._emit_history()

    def _dialog(self):
        from cuvio.ui.music_edit_dialog import AnalysisWorker, MusicEditDialog

        dialog = MusicEditDialog(self.window.controller, self.window)
        media = self.window.controller.project.media
        worker = AnalysisWorker(media[dialog.music_id()], [media[i] for i in dialog.rush_ids()])
        results = {}
        worker.completed.connect(lambda music, rushes: results.update(music=music, rushes=rushes))
        worker.run()
        dialog.set_analysis(results["music"], results["rushes"])
        return dialog

    def test_the_command_is_in_the_file_menu(self) -> None:
        command = self.commands.registry.get("file.music_edit")
        self.assertEqual(command.menu, "Fichier")
        self.assertEqual(command.shortcuts, ("Ctrl+Alt+B",))
        self.assertEqual(self.commands.registry.shortcut_conflicts(), {})

    def test_the_dialog_lists_music_and_rushes(self) -> None:
        from cuvio.ui.music_edit_dialog import MusicEditDialog

        dialog = MusicEditDialog(self.window.controller, self.window)
        self.assertEqual(dialog.music_combo.count(), 1)
        self.assertEqual(dialog.rush_list.count(), 2)
        self.assertEqual(len(dialog.rush_ids()), 2)
        self.assertIn("pour toute la musique", dialog.rush_total.text())
        self.assertFalse(dialog.create_button.isEnabled())
        dialog.close()

    def test_analysis_plan_and_sequence_in_one_undo(self) -> None:
        dialog = self._dialog()
        self.assertAlmostEqual(dialog.music_analysis.bpm, 120, delta=4)
        self.assertTrue(dialog.plan.shots)
        self.assertTrue(dialog.create_button.isEnabled())
        energetic = len(dialog.plan.shots)
        dialog.pace_buttons["calme"].click()
        self.assertLessEqual(len(dialog.plan.shots), energetic)
        dialog.pace_buttons["auto"].click()
        dialog.create_sequence()
        controller = self.window.controller
        project = controller.project
        self.assertEqual(project.active_sequence.name, "Montage musique")
        self.assertEqual((project.settings.width, project.settings.height), (320, 568))
        videos = sorted((c for c in project.timeline.clips if c.track == 0),
                        key=lambda c: c.timeline_start_us)
        music = [c for c in project.timeline.clips if c.track == 2]
        self.assertEqual(len(music), 1)
        self.assertEqual(videos[0].timeline_start_us, 0)
        for a, b in zip(videos, videos[1:]):
            self.assertEqual(a.timeline_end_us, b.timeline_start_us)          # sans trou
            index = frame_index_at(b.timeline_start_us, 30, 1)
            self.assertEqual(frame_start_us(index, 30, 1), b.timeline_start_us)  # sur une image
        self.assertEqual(videos[-1].timeline_end_us, music[0].timeline_end_us)
        media = project.media
        self.assertTrue(all(c.muted for c in videos if media[c.media_id].has_audio))
        self.assertEqual(music[0].source_in_us, round(dialog.plan.music_start_s * S))
        controller.undo()
        self.assertEqual([s.name for s in project.sequences] if controller.project is project
                         else [s.name for s in controller.project.sequences], ["Séquence 1"])

    def test_retouches_in_the_dialog_v0151(self) -> None:
        dialog = self._dialog()
        self.assertTrue(dialog.other_button.isEnabled())
        self.assertFalse(dialog.change_button.isEnabled())          # aucun plan choisi
        cuts = [(s.start_s, s.end_s) for s in dialog.plan.shots]
        dialog.other_button.click()
        self.assertEqual(dialog.variant, 1)
        self.assertEqual([(s.start_s, s.end_s) for s in dialog.plan.shots], cuts)
        dialog.strip.select(0)
        self.assertTrue(dialog.change_button.isEnabled())
        self.assertIn("Plan 1/", dialog.shot_label.text())
        before = (dialog.plan.shots[0].media_id, dialog.plan.shots[0].source_in_s)
        dialog.change_button.click()
        self.assertNotEqual((dialog.plan.shots[0].media_id, dialog.plan.shots[0].source_in_s),
                            before)
        self.assertTrue(dialog.punch_box.isChecked())
        self.assertTrue(dialog.fill_box.isChecked())
        dialog.close()

    def test_choice_change_asks_for_a_new_analysis(self) -> None:
        dialog = self._dialog()
        dialog.rush_list.item(0).setCheckState(dialog.rush_list.item(0).checkState().__class__.Unchecked)
        self.assertFalse(dialog.create_button.isEnabled())
        self.assertIn("relance", dialog.summary.text())


if __name__ == "__main__":
    unittest.main()
