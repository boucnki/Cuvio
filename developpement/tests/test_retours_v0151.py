"""V0.15.1 : retours du test de la V0.15.0 (piste graphique, export plus
rapide, fréquence des téléphones) et retouches du montage sur la musique."""

from __future__ import annotations

import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import numpy as np  # noqa: E402

from cuvio.core.models import MediaAsset, Project, TimelineClip  # noqa: E402
from cuvio.core.models.title import TitleClip  # noqa: E402

from test_musique_v0150 import _ffmpeg, _frames, _music  # noqa: E402

S = 1_000_000
ENCODERS = {"libx264": "libx264", "aac": "aac", "h264_hw": None, "hevc_hw": None}


def _media(media_id: str, width=1080, height=1920, *, audio=True, duration=60 * S,
           image=False) -> MediaAsset:
    return MediaAsset.from_dict({
        "id": media_id, "source_path": __file__, "filename": f"{media_id}.mp4",
        "duration_us": duration, "width": width, "height": height,
        "fps_numerator": 30, "fps_denominator": 1, "has_video": True, "has_audio": audio,
        "media_kind": "image" if image else "video"})


class FrameRateTests(unittest.TestCase):
    def test_phone_averages_snap_to_a_standard_rate(self) -> None:
        from cuvio.services.media_library import normalized_sequence_rate as rate

        self.assertEqual(rate(453961, 19174), (24000, 1001))   # 23,68 i/s (Pixel)
        self.assertEqual(rate(109375, 4234), (25, 1))          # 25,83 i/s
        self.assertEqual(rate(30050, 1000), (30, 1))
        self.assertEqual(rate(48, 1), (48, 1))                 # choix délibéré
        self.assertEqual(rate(12, 1), (12, 1))


class GraphicTrackTests(unittest.TestCase):
    def _engine(self):
        from cuvio.engines.timeline_engine import TimelineEngine

        project = Project()
        project.media["v"] = _media("v")
        project.media["p"] = _media("p", image=True, duration=5 * S)
        engine = TimelineEngine(project.timeline)
        engine.timeline.video_track_count = 2
        return project, engine

    def test_a_title_keeps_its_track_graphic(self) -> None:
        from cuvio.engines.timeline_engine import TimelineError

        project, engine = self._engine()
        title = engine.insert_title("Salut", 1 * S, 4 * S, track=1)
        with self.assertRaises(TimelineError):
            engine.set_track_state(title.track, "graphic", False)
        # Un projet resté dans cet état (V0.15.0) se répare à la prochaine action.
        project.timeline.track_state(title.track).graphic = False
        engine.insert_media(project.media["p"], 6 * S, ripple_on_collision=True, track=1)
        self.assertTrue(project.timeline.track_state(title.track).graphic)

    def test_a_drop_inside_a_clip_goes_on_the_track_above(self) -> None:
        project, engine = self._engine()
        engine.insert_media(project.media["v"], 0, track=0)
        engine.insert_title("Salut", 1 * S, 4 * S, track=1)
        clip = engine.insert_media(project.media["p"], 2 * S, ripple_on_collision=True, track=0)
        tracks = project.timeline.video_track_ids
        self.assertEqual(clip.timeline_start_us, 2 * S)
        self.assertEqual(project.timeline.video_track_count, 3)
        self.assertEqual(clip.track, project.timeline.video_track_ids[2])   # V2 a le titre
        later = engine.insert_media(project.media["p"], 20 * S, ripple_on_collision=True, track=0)
        self.assertEqual(later.track, tracks[1])              # V2 libre à 20 s


class SegmentPlanTests(unittest.TestCase):
    def _montage(self, shots=60, length=600_000):
        project = Project()
        project.settings.width, project.settings.height = 1080, 1920
        project.settings.fps_numerator, project.settings.fps_denominator = 30, 1
        for k in range(8):
            project.media[f"r{k}"] = _media(f"r{k}")
        project.media["m"] = _media("m", audio=True)
        project.media["m"].has_video = False
        for i in range(shots):
            project.timeline.clips.append(TimelineClip(
                id=f"c{i}", media_id=f"r{i % 8}", timeline_start_us=i * length,
                source_in_us=(i * 7 % 40) * S, source_out_us=(i * 7 % 40) * S + length,
                track=0, muted=True))
        project.timeline.clips.append(TimelineClip(
            id="music", media_id="m", timeline_start_us=0, source_in_us=0,
            source_out_us=shots * length, track=2))
        return project

    def _settings(self, project):
        from cuvio.engines import export_presets as ep

        return ep.build_export_settings(project, ep.ExportChoice(preset="discord"), ENCODERS)

    def test_many_short_shots_make_many_parts_cut_between_clips(self) -> None:
        from cuvio.engines.segment_export import plan_segments

        project = self._montage()
        segments = plan_segments(project, self._settings(project), 2)
        self.assertGreaterEqual(len(segments), 8)
        starts = {c.timeline_start_us for c in project.timeline.clips if c.track == 0}
        for _a, b in segments[:-1]:
            self.assertIn(b, starts)                         # aucun clip coupé en deux
        self.assertEqual(segments[0][0], 0)
        self.assertEqual(segments[-1][1], project.timeline.duration_us)

    def test_workers_follow_the_processor(self) -> None:
        from cuvio.engines.export_engine import ExportEngine
        from cuvio.engines.segment_export import parallel_workers

        with mock.patch("os.cpu_count", return_value=8):
            self.assertEqual(parallel_workers(), 4)
        with mock.patch("os.cpu_count", return_value=2):
            self.assertEqual(parallel_workers(), 1)
        settings = mock.Mock(video_encoder="h264_nvenc")
        self.assertEqual(ExportEngine._parallel_limit(settings, 4), 4)     # 3 cartes + le son
        settings = mock.Mock(video_encoder="libx264")
        self.assertEqual(ExportEngine._parallel_limit(settings, 4), 5)

    def test_sound_job_skips_muted_rushes(self) -> None:
        from cuvio.engines.export_engine import _audible_project

        project = self._montage()
        audible = _audible_project(project)
        self.assertEqual(len(audible.timeline.clips), 2)       # la musique + le dernier plan
        self.assertEqual(audible.timeline.duration_us, project.timeline.duration_us)

    def test_parts_decode_only_what_they_show(self) -> None:
        from cuvio.engines.export_engine import ExportEngine
        from cuvio.engines.segment_export import plan_segments, segment_project

        project = self._montage()
        engine = ExportEngine()
        engine.merge_gap_us = 1_000_000
        decoded = 0
        for a, b in plan_segments(project, self._settings(project), 2):
            part = segment_project(project, a, b)
            decoded += sum(i.duration_us for i in engine._clip_input_plan(part)  # noqa: SLF001
                           if project.media[i.media_id].width)
        shown = project.timeline.duration_us
        self.assertLess(decoded, 2.3 * shown)        # musique comprise, plus de passages sautés

    def test_plain_bottom_clip_skips_the_rgba_canvas(self) -> None:
        from cuvio.engines import export_presets as ep
        from cuvio.engines.export_engine import ExportEngine

        project = self._montage(shots=2)
        project.media["r1"].width, project.media["r1"].height = 1920, 1080
        engine = ExportEngine()
        settings = ep.build_export_settings(project, ep.ExportChoice(preset="project"), ENCODERS)
        with mock.patch.object(engine, "_title_descriptors", return_value=[]):
            script = engine._build_filter_script(project, settings)  # noqa: SLF001
        self.assertNotIn("[ecan", script)
        self.assertIn("pad=w=1080:h=1920", script)
        project.timeline.clips[0].position_x = 50.0
        with mock.patch.object(engine, "_title_descriptors", return_value=[]):
            script = engine._build_filter_script(project, settings)  # noqa: SLF001
        self.assertIn("[ecan0]", script)

    def test_the_queue_runs_a_few_at_a_time(self) -> None:
        from cuvio.engines.export_engine import ExportEngine

        engine = ExportEngine()
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            marker = root / "running"
            code = (
                "import os,sys,time,pathlib;m=pathlib.Path(sys.argv[1]);"
                "m.mkdir(exist_ok=True);n=len(os.listdir(m));"
                "open(m/str(os.getpid()),'w').close();"
                "f=open(sys.argv[3],'a');f.write(str(n)+'\\n');f.close();time.sleep(0.3);"
                "os.remove(m/str(os.getpid()));open(sys.argv[2],'w').write('x')"
            )
            log = root / "log.txt"
            jobs = [([sys.executable, "-c", code, str(marker), str(root / f"o{i}"), str(log)],
                     root / f"o{i}", 1) for i in range(6)]
            engine._run_parallel(jobs, 6, None, None, 0, 100, "test", limit=2)  # noqa: SLF001
            self.assertTrue(all((root / f"o{i}").is_file() for i in range(6)))
            seen = [int(x) for x in log.read_text().split()]
            self.assertLessEqual(max(seen), 1)            # jamais plus de 2 en même temps


class MusicRetouchTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        from cuvio.services.music_edit import music_from_samples, rush_from_frames

        cls.music = music_from_samples(_music())
        cls.rushes = [
            rush_from_frames(f"r{i}", f"r{i}", 40.0, _frames(40.0, seed=i)) for i in range(6)
        ]

    def _plan(self, **options):
        from cuvio.services.music_edit import plan_music_edit

        return plan_music_edit(self.music, self.rushes, **options)

    def test_faces_raise_the_interest(self) -> None:
        from cuvio.services.music_edit import rush_from_frames

        frames = _frames(20.0, seed=4)
        faces = np.zeros(frames.shape[0])
        faces[40:60] = 0.9
        centres = np.full(frames.shape[0], -1.0)
        centres[40:60] = 0.3
        plain = rush_from_frames("a", "a", 20.0, frames)
        with_faces = rush_from_frames("a", "a", 20.0, frames, faces=faces, face_x=centres)
        self.assertTrue(with_faces.has_faces)
        self.assertGreater(np.mean(with_faces.interest[42:58]) - np.mean(plain.interest[42:58]),
                           np.mean(with_faces.interest[0:10]) - np.mean(plain.interest[0:10]))
        self.assertAlmostEqual(with_faces.face_center(10.5, 14.5), 0.3, places=2)
        self.assertIsNone(with_faces.face_center(1.0, 4.0))

    def test_analysis_is_kept_on_disk(self) -> None:
        from cuvio.services.music_edit import RushAnalysis, load_cached_rush, save_cached_rush

        rush = self.rushes[0]
        self.assertEqual(RushAnalysis.from_dict(rush.to_dict()).segments, rush.segments)
        media = _media("x")
        with tempfile.TemporaryDirectory() as folder:
            self.assertIsNone(load_cached_rush(media, Path(folder)))
            save_cached_rush(media, rush, Path(folder))
            again = load_cached_rush(media, Path(folder))
        self.assertEqual(again.interest, rush.interest)
        self.assertEqual(again.media_id, "x")

    def test_another_version_keeps_the_cuts_and_changes_the_moments(self) -> None:
        first = self._plan(whole_music=True)
        other = self._plan(whole_music=True, variant=1)
        self.assertEqual([(s.start_s, s.end_s) for s in first.shots],
                         [(s.start_s, s.end_s) for s in other.shots])
        changed = sum((a.media_id, a.source_in_s) != (b.media_id, b.source_in_s)
                      for a, b in zip(first.shots, other.shots))
        self.assertGreater(changed, len(first.shots) // 3)
        self.assertEqual(other.variant, 1)

    def test_change_one_shot(self) -> None:
        from cuvio.services.music_edit import reassign_shot

        plan = self._plan()
        before = (plan.shots[5].media_id, plan.shots[5].source_in_s)
        self.assertTrue(reassign_shot(plan, 5, self.rushes))
        self.assertNotEqual((plan.shots[5].media_id, plan.shots[5].source_in_s), before)
        # Toujours aucun passage pris deux fois.
        windows = {}
        for shot in plan.shots:
            for a, b in windows.get(shot.media_id, []):
                self.assertFalse(shot.source_in_s < b - 0.01 and a + 0.01 < shot.source_in_s + shot.duration_s)
            windows.setdefault(shot.media_id, []).append((shot.source_in_s, shot.source_in_s + shot.duration_s))

    def test_move_a_cut_by_one_beat(self) -> None:
        from cuvio.services.music_edit import shift_cut

        plan = self._plan()
        index = next(i for i, s in enumerate(plan.shots[:-1]) if s.duration_s > 1.2
                     and plan.shots[i + 1].duration_s > 1.2)
        cut = plan.shots[index].end_s
        self.assertTrue(shift_cut(plan, self.music, index, 1, self.rushes))
        beats = np.asarray(self.music.beats)
        later = beats[beats > cut + 0.02][0]
        self.assertAlmostEqual(plan.shots[index].end_s, later, places=3)
        self.assertAlmostEqual(plan.shots[index + 1].start_s, later, places=3)
        self.assertTrue(shift_cut(plan, self.music, index, -1, self.rushes))
        self.assertAlmostEqual(plan.shots[index].end_s, cut, places=3)
        self.assertFalse(shift_cut(plan, self.music, len(plan.shots) - 1, 1, self.rushes))

    def test_punches_land_on_strong_downbeats(self) -> None:
        plan = self._plan(whole_music=True, punches=True)
        punched = [s for s in plan.shots if s.punch]
        self.assertTrue(punched)
        beats = self.music.beats
        for shot in punched:
            index = int(np.argmin(np.abs(np.asarray(beats) - shot.start_s)))
            self.assertTrue(self.music.is_downbeat(index))
            self.assertGreaterEqual(shot.energy, 0.6)
        flags = [s.punch for s in plan.shots]
        self.assertFalse(any(a and b for a, b in zip(flags, flags[1:])))   # jamais deux de suite
        self.assertFalse(any(s.punch for s in self._plan(whole_music=True).shots))


class RushDecodeTests(unittest.TestCase):
    def test_colour_frames_and_squares(self) -> None:
        from cuvio.services.music_edit import decode_rush_frames, face_curves, gray_squares

        ffmpeg = _ffmpeg()
        if not ffmpeg:
            self.skipTest("FFmpeg absent")
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "r.mp4"
            subprocess.run([ffmpeg, "-v", "error", "-y", "-f", "lavfi", "-i",
                            "testsrc2=s=320x568:r=30:d=3", "-c:v", "libx264", "-preset",
                            "ultrafast", "-pix_fmt", "yuv420p", str(path)], check=True)
            frames = decode_rush_frames(str(path), 108, 192, ffmpeg=ffmpeg)
        self.assertEqual(frames.shape[1:], (192, 108, 3))
        self.assertGreaterEqual(frames.shape[0], 11)
        self.assertEqual(gray_squares(frames).shape[1:], (96, 96))
        curves = face_curves(frames)
        if curves is not None:                      # pas de visage dans une mire
            self.assertEqual(float(curves[0].max()), 0.0)


class MusicSequenceTests(unittest.TestCase):
    def test_landscape_rush_fills_a_vertical_frame_with_punch(self) -> None:
        from cuvio.controllers.app_controller import AppController
        from cuvio.services.music_edit import MusicEditPlan, PlannedShot

        from PySide6.QtWidgets import QApplication

        QApplication.instance() or QApplication([])
        playback = mock.MagicMock()
        playback.timeline_position_us = 0
        controller = AppController(playback)
        project = controller.project
        project.media["v"] = _media("v", 1080, 1920)
        project.media["h"] = _media("h", 1920, 1080)
        music = _media("m", audio=True)
        music.has_video = False
        project.media["m"] = music
        shots = [
            PlannedShot(0.0, 1.0, 0.8, "v", 2.0),
            PlannedShot(1.0, 2.0, 0.9, "h", 3.0, punch=True, focus_x=0.25),
            PlannedShot(2.0, 2.51, 0.9, "h", 9.0),
        ]
        plan = MusicEditPlan(0.0, 2.51, shots, "auto", 60.0, 4.0, 9.0, False)
        controller.create_music_edit("m", plan)
        clips = sorted((c for c in controller.project.timeline.clips if c.track == 0),
                       key=lambda c: c.timeline_start_us)
        # V0.16.2 : format de la majorité (le rush paysage, 1,5 s sur 2,5 s) ; le
        # rush vertical, dans l'autre sens, est entier sur fond flou (avant : 316 %).
        self.assertEqual((project.settings.width, project.settings.height), (1920, 1080))
        self.assertEqual(clips[0].scale_percent, 100.0)
        self.assertEqual([e.kind for e in clips[0].effects], ["fond_flou"])
        wide = clips[1]
        self.assertEqual(wide.scale_percent, 100.0)
        self.assertEqual(wide.effects, [])
        keys = wide.keyframes_for("scale_percent")
        self.assertGreater(keys[0].value, wide.scale_percent)
        self.assertAlmostEqual(keys[-1].value, wide.scale_percent, places=2)
        # 2,51 s à 30 i/s : l'image de la coupe est à 2,5 s (jamais après le temps).
        self.assertEqual(clips[2].timeline_end_us, 2_500_000)


if __name__ == "__main__":
    unittest.main()
