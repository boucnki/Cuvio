"""V0.8.0: face tracks, blur windows, render filters, clip model."""
import subprocess
import time
import tempfile
import unittest
from pathlib import Path

from cuvio.core.models import TimelineClip
from cuvio.engines.ai import face_blur as fb


def sample(t_ms, x, y, w=0.1, h=0.15, score=0.9):
    return fb.FaceSample(t_ms * 1000, x, y, w, h, score)


def frames_two_people(count=40):
    frames = []
    for i in range(count):
        t = i * 100
        frames.append((t * 1000, [sample(t, 0.2 + i * 0.002, 0.3), sample(t, 0.65, 0.35, 0.05, 0.08, 0.85)]))
    return frames


class TrackTests(unittest.TestCase):
    def test_two_people_two_tracks(self):
        tracks = fb.build_tracks(frames_two_people())
        self.assertEqual(len(tracks), 2)
        self.assertEqual(tracks[0].track_id, 1)
        self.assertGreater(tracks[0].importance, tracks[1].importance)
        analysis = fb.FaceAnalysis(640, 360, 0, 4_000_000, 100_000, tuple(tracks))
        self.assertEqual(analysis.main_track_id(), 1)
        self.assertEqual(analysis.default_selection(), (2,))
        again = fb.FaceAnalysis.from_dict(analysis.to_dict())
        self.assertEqual(again.tracks[1].samples, tracks[1].samples)

    def test_nested_box_removed_and_unsure_not_selected(self):
        big = sample(0, 0.3, 0.3, 0.3, 0.4)
        eye = sample(0, 0.35, 0.35, 0.05, 0.05)
        self.assertEqual(fb.suppress_nested([eye, big]), [big])
        frames = [(i * 100_000, [sample(i * 100, 0.2, 0.2), sample(i * 100, 0.7, 0.1, score=0.7)])
                  for i in range(30)]
        analysis = fb.FaceAnalysis(640, 360, 0, 3_000_000, 100_000, tuple(fb.build_tracks(frames)))
        self.assertEqual(analysis.default_selection(), ())  # unsure object stays unchecked

    def test_missed_detections_stay_blurred_and_long_gap_hides(self):
        samples = [sample(t, 0.4, 0.4) for t in (0, 100, 200, 900, 1000)]  # 0.7 s miss
        samples += [sample(t, 0.4, 0.4) for t in (3000, 3100)]  # 2 s absence
        track = fb.FaceTrack(1, tuple(samples))
        window = fb.blur_window(track, 33_333)
        def visible(ms):
            index = min(range(len(window.times_us)), key=lambda i: abs(window.times_us[i] - ms * 1000))
            return window.xs[index] is not None
        self.assertTrue(visible(500))
        self.assertFalse(visible(2000))
        self.assertTrue(visible(3050))
        self.assertTrue(visible(-150))  # edge margin before the first detection

    def test_face_coming_closer_gets_new_window(self):
        samples = [sample(i * 100, 0.4, 0.3, 0.08 + i * 0.006, 0.12) for i in range(60)]
        analysis = fb.FaceAnalysis(640, 360, 0, 6_000_000, 100_000, (fb.FaceTrack(1, tuple(samples)),))
        windows = fb.blur_windows(analysis, [1], 33_333)
        self.assertGreater(len(windows), 1)
        self.assertLessEqual(len(windows), fb.MAX_SEGMENTS)
        self.assertLess(windows[0].w, windows[-1].w)


class RenderTests(unittest.TestCase):
    def test_command_lines_and_filters(self):
        track = fb.FaceTrack(1, tuple(sample(t, 0.2 + t / 10000, 0.3) for t in range(0, 2000, 100)))
        windows = [fb.blur_window(track, 33_333)]
        lines = fb.command_lines(windows, seek_start_us=500_000, first_us=500_000,
                                 last_us=2_500_000, name="fbt", frame_interval_us=33_333)
        self.assertTrue(lines[0].startswith("0.000000 crop@fbtc0 x iw*"))
        self.assertTrue(any("overlay@fbto0 x W*4" in line for line in lines))
        filters = fb.render_filters(windows, "c.cmd", "fbt", "flou",
                                    fb.active_spans(windows, 500_000, 33_333))
        self.assertEqual(len(filters), 1)
        self.assertTrue(filters[0].startswith("sendcmd=f='c.cmd',split=2["))
        self.assertIn("alphamerge", filters[0])
        self.assertIn("enable='between(t,", filters[0])
        self.assertFalse(filters[0].endswith("]"))  # la chaine continue apres

    def test_many_windows_graph_starts_quickly(self):
        """V0.8.1 : 15 fenetres en losanges enchaines ne demarraient jamais."""
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            source = root / "src.mp4"
            subprocess.run(["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i",
                            "testsrc2=s=480x270:r=30:d=4", "-pix_fmt", "yuv420p", str(source)],
                           check=True)
            windows = []
            for number in range(24):
                track = fb.FaceTrack(1, tuple(sample(t, 0.1 + number * 0.02, 0.2, 0.1 + number * 0.004, 0.2)
                                              for t in range(0, 4001, 100)))
                windows.append(fb.blur_window(track, 33_333))
            command = root / "f.cmd"
            command.write_text("\n".join(fb.command_lines(
                windows, seek_start_us=0, first_us=0, last_us=4_000_000, name="fbm",
                frame_interval_us=33_333)) + "\n")
            filters = fb.render_filters(windows, __import__("cuvio.services.face_blur_service", fromlist=["x"])._escape_filter_path(str(command)), "fbm",
                                        "flou", fb.active_spans(windows, 0, 33_333))
            graph = "[0:v]" + ",".join(filters) + "[v]"
            started = time.time()
            raw = subprocess.run(["ffmpeg", "-v", "error", "-i", str(source), "-filter_complex",
                                  graph, "-map", "[v]", "-pix_fmt", "rgba", "-f", "rawvideo", "-"],
                                 capture_output=True, timeout=60)
            self.assertEqual(raw.returncode, 0, raw.stderr[-400:])
            self.assertEqual(len(raw.stdout), 120 * 480 * 270 * 4)
            self.assertLess(time.time() - started, 30)

    def test_real_ffmpeg_graph_blurs_only_the_window(self):
        import numpy as np
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            source = root / "src.mp4"
            subprocess.run(["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i",
                            "testsrc2=s=320x240:r=30:d=2", "-pix_fmt", "yuv420p", str(source)],
                           check=True)
            track = fb.FaceTrack(1, tuple(sample(t, 0.1, 0.1, 0.3, 0.3) for t in range(0, 2001, 100)))
            windows = [fb.blur_window(track, 33_333)]
            command = root / "f.cmd"
            command.write_text("\n".join(fb.command_lines(
                windows, seek_start_us=0, first_us=0, last_us=2_000_000, name="fbz",
                frame_interval_us=33_333)) + "\n")
            filters = fb.render_filters(windows, __import__("cuvio.services.face_blur_service", fromlist=["x"])._escape_filter_path(str(command)), "fbz",
                                        "flou_fort", fb.active_spans(windows, 0, 33_333))
            graph = "[0:v]" + ",".join(filters) + "[v]"
            raw = subprocess.run(["ffmpeg", "-v", "error", "-i", str(source), "-filter_complex",
                                  graph, "-map", "[v]", "-frames:v", "20", "-pix_fmt", "rgb24",
                                  "-f", "rawvideo", "-"], capture_output=True)
            self.assertEqual(raw.returncode, 0, raw.stderr[-400:])
            ref = subprocess.run(["ffmpeg", "-v", "error", "-i", str(source), "-frames:v", "20",
                                  "-pix_fmt", "rgb24", "-f", "rawvideo", "-"], capture_output=True)
            out = np.frombuffer(raw.stdout, np.uint8).reshape(-1, 240, 320, 3).astype(int)
            src = np.frombuffer(ref.stdout, np.uint8).reshape(-1, 240, 320, 3).astype(int)
            frame = 10
            centre = np.abs(out[frame, 80:110, 75:105] - src[frame, 80:110, 75:105]).mean()
            outside = np.abs(out[frame, 180:230, 220:310] - src[frame, 180:230, 220:310]).mean()
            self.assertGreater(centre, 8.0)   # the face window is blurred
            self.assertLess(outside, 2.0)     # the rest is untouched
            # Colour preserved (no grey negotiation through the mask branch).
            self.assertGreater(np.abs(out[frame, 180:230, 220:310, 0] - out[frame, 180:230, 220:310, 1]).mean(), 5)


class ModelTests(unittest.TestCase):
    def test_roundtrip(self):
        clip = TimelineClip(id="c", media_id="m", timeline_start_us=0, source_in_us=0,
                            source_out_us=1_000_000)
        self.assertNotIn("face_blur_tracks", clip.to_dict())
        clip.face_blur_key = "ab12"
        clip.face_blur_tracks = (3, 1)
        clip.face_blur_style = "flou_fort"
        again = TimelineClip.from_dict(clip.to_dict())
        self.assertEqual(again.face_blur_tracks, (1, 3))
        self.assertEqual(again.face_blur_style, "flou_fort")
        self.assertEqual(again.face_blur_key, "ab12")

    def test_maximale_stabilisation_survives_reload(self):
        clip = TimelineClip(id="c", media_id="m", timeline_start_us=0, source_in_us=0,
                            source_out_us=1_000_000)
        clip.stabilize_mode, clip.stabilize_key, clip.stabilize_zoom = "maximale", "ab", 1.5
        self.assertEqual(TimelineClip.from_dict(clip.to_dict()).stabilize_mode, "maximale")


if __name__ == "__main__":
    unittest.main()
