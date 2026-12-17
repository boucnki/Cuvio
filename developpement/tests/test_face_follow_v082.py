"""V0.8.2: recadrage 9:16 qui suit le visage."""
import subprocess
import tempfile
import unittest
from pathlib import Path

import numpy as np

from cuvio.engines import export_presets as ep
from cuvio.engines.ai import face_blur as fb
from cuvio.engines.ai import face_follow as ff
from cuvio.engines.export_engine import ExportSettings, _video_post_lines


def face(t, x, w=0.1):
    return fb.FaceSample(t, x, 0.3, w, 0.15, 0.9)


def analysis(samples_by_track):
    tracks = tuple(
        fb.FaceTrack(i + 1, tuple(s), i + 1) for i, s in enumerate(samples_by_track)
    )
    return fb.FaceAnalysis(640, 360, 0, 10_000_000, 100_000, tracks)


class FollowMathTests(unittest.TestCase):
    def test_frame_follows_slow_move_and_clamps(self):
        track = [face(t * 100_000, 0.2 + t * 0.006) for t in range(100)]
        a = analysis([track])
        raw = ff.raw_centres(a, 0, 9_900_000, 33_333)
        centres = ff.smooth_centres(raw, 33_333)
        self.assertLess(centres[10], centres[-10])
        fraction = ff.crop_fraction(3414, 1920, 1080, 1920)
        self.assertAlmostEqual(fraction, 0.3163, places=3)
        self.assertGreaterEqual(ff.crop_x(0.0, fraction), 0.0)
        self.assertLessEqual(ff.crop_x(1.0, fraction), 1.0 - fraction + 1e-9)

    def test_shot_change_cuts_instead_of_gliding(self):
        left = [face(t * 100_000, 0.15 + 0.1) for t in range(30)]
        right = [face(t * 100_000, 0.8 + 0.05) for t in range(30, 60)]
        a = analysis([left + right])
        raw = ff.raw_centres(a, 0, 5_900_000, 33_333)
        centres = ff.smooth_centres(raw, 33_333)
        # Autour de la coupe (3 s = image ~90) : saut net, pas de glissement.
        step = max(abs(centres[i + 1] - centres[i]) for i in range(80, 100))
        self.assertGreater(step, 0.3)

    def test_no_face_gives_centre(self):
        a = fb.FaceAnalysis(640, 360, 0, 10_000_000, 100_000, ())
        centres = ff.smooth_centres(ff.raw_centres(a, 0, 1_000_000, 33_333), 33_333)
        self.assertTrue(all(abs(c - 0.5) < 1e-9 for c in centres))

    def test_jitter_is_absorbed(self):
        rng = np.random.default_rng(1)
        track = [face(t * 100_000, 0.5 + rng.normal(scale=0.01)) for t in range(60)]
        centres = ff.smooth_centres(ff.raw_centres(analysis([track]), 0, 5_900_000, 33_333), 33_333)
        self.assertLess(max(centres) - min(centres), 0.02)


class SettingsTests(unittest.TestCase):
    def test_option_exists_and_uses_cover_frame(self):
        self.assertIn("follow", ep.FIT_MODES)
        self.assertEqual(ep.FIT_LABELS["follow"], "Recadrer en suivant le visage")
        self.assertEqual(ep.composition_frame(1080, 1920, 1920, 1080, "follow"),
                         ep.composition_frame(1080, 1920, 1920, 1080, "crop"))

    def test_post_graph_uses_sendcmd_crop_or_falls_back(self):
        base = dict(key="k", label="l", description="d", width=3414, height=1920,
                    fps_numerator=30, fps_denominator=1, audio_sample_rate=48000, preset="fast",
                    output_width=1080, output_height=1920, fit_mode="follow")
        with_file = ExportSettings(**base, follow_command_file="c\\:/x.cmd")
        text = "\n".join(_video_post_lines(with_file, "v"))
        self.assertIn("sendcmd=f='c\\:/x.cmd'", text)
        self.assertIn("crop@follow=1080:1920", text)
        without = "\n".join(_video_post_lines(ExportSettings(**base), "v"))
        self.assertNotIn("sendcmd", without)
        self.assertIn("crop=1080:1920", without)

    def test_real_ffmpeg_crop_moves(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            source = root / "s.mp4"
            subprocess.run(["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i",
                            "testsrc2=s=640x360:r=30:d=2", "-pix_fmt", "yuv420p", str(source)], check=True)
            cmd = root / "f.cmd"
            cmd.write_text("0.0000 crop@follow x 0;\n1.0000 crop@follow x 300;\n")
            raw = subprocess.run(
                ["ffmpeg", "-v", "error", "-i", str(source), "-filter_complex",
                 f"[0:v]sendcmd=f='{__import__('cuvio.services.face_blur_service', fromlist=['x'])._escape_filter_path(str(cmd))}',crop@follow=200:360:(iw-200)/2:(ih-360)/2,setsar=1[v]",
                 "-map", "[v]", "-pix_fmt", "rgb24", "-f", "rawvideo", "-"], capture_output=True)
            self.assertEqual(raw.returncode, 0, raw.stderr[-300:])
            frames = np.frombuffer(raw.stdout, np.uint8).reshape(-1, 360, 200, 3).astype(int)
            ref = subprocess.run(["ffmpeg", "-v", "error", "-i", str(source), "-pix_fmt", "rgb24",
                                  "-f", "rawvideo", "-"], capture_output=True)
            src = np.frombuffer(ref.stdout, np.uint8).reshape(-1, 360, 640, 3).astype(int)
            self.assertLess(np.abs(frames[5] - src[5][:, 0:200]).mean(), 3)
            self.assertLess(np.abs(frames[45] - src[45][:, 300:500]).mean(), 3)


if __name__ == "__main__":
    unittest.main()
