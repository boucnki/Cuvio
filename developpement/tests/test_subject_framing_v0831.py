"""V0.8.3.1 : suivi robuste (ancrage visage), cadrage sur le sujet, proxy d'analyse."""
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import numpy as np

from cuvio.core.models import MediaAsset, TimelineClip
from cuvio.engines.ai import subject_tracking as st
from cuvio.services import analysis_source


def media(w=1280, h=720, codec="h264", path="/tmp/x.mp4", dur=4_000_000):
    return MediaAsset(id="m", source_path=path, filename=Path(path).name, duration_us=dur,
                      width=w, height=h, fps_numerator=30, fps_denominator=1,
                      video_codec=codec, has_audio=False)


def clip(dur=4_000_000):
    return TimelineClip(id="c", media_id="m", timeline_start_us=0, source_in_us=0,
                        source_out_us=dur, track=0)


def track_at(cx, cy, person=False, focus=(0.5, 0.5), dur=4_000_000, w=0.1, h=0.2):
    samples = tuple(st.SubjectSample(t, cx - w / 2, cy - h / 2, w, h)
                    for t in range(0, dur + 1, 100_000))
    return st.SubjectTrack("k", 0, samples, person=person, focus_x=focus[0], focus_y=focus[1])


class AnchorTests(unittest.TestCase):
    def test_wrong_tracker_is_corrected_by_faces(self):
        # Le suiveur saute sur une autre personne entre 1 et 2 s ; le visage, non.
        samples, faces = [], []
        for t in range(0, 3_000_001, 100_000):
            face_x = 0.3 + t / 3_000_000 * 0.2
            vit_x = 0.8 if 1_000_000 <= t <= 2_000_000 else face_x
            samples.append(st.SubjectSample(t, vit_x - 0.1, 0.1, 0.2, 0.8))
            faces.append((t, face_x, 0.2, 0.05, 0.08))
        out, fx, fy = st.anchor_on_faces(samples, faces, 0, (0.2, 0.1, 0.2, 0.8))
        for s in out:
            face_x = 0.3 + s.time_us / 3_000_000 * 0.2
            self.assertAlmostEqual(s.x + s.w * fx, face_x, places=3)
        self.assertAlmostEqual(fy, 0.5 + (0.2 - 0.5) / 0.8, places=3)

    def test_gap_uses_tracker_with_fading_correction(self):
        samples = [st.SubjectSample(t, 0.40, 0.1, 0.2, 0.8) for t in range(0, 4_000_001, 100_000)]
        faces = [(t, 0.55, 0.2, 0.05, 0.08) for t in range(0, 1_000_001, 100_000)]
        out, fx, _fy = st.anchor_on_faces(samples, faces, 0, (0.45, 0.1, 0.2, 0.8))
        by_t = {s.time_us: s for s in out}
        self.assertAlmostEqual(by_t[1_000_000].x, 0.45, places=3)   # ancré
        self.assertAlmostEqual(by_t[3_500_000].x, 0.40, places=3)   # suiveur seul
        self.assertTrue(0.40 < by_t[1_500_000].x < 0.45)             # transition

    def test_no_face_near_reference(self):
        samples = [st.SubjectSample(t, 0.4, 0.1, 0.2, 0.8) for t in range(0, 1_000_001, 100_000)]
        faces = [(9_000_000, 0.5, 0.2, 0.05, 0.08)]
        self.assertIsNone(st.anchor_on_faces(samples, faces, 0, (0.4, 0.1, 0.2, 0.8)))

    def test_track_roundtrip_keeps_person_focus(self):
        t = track_at(0.5, 0.5, person=True, focus=(0.4, 0.15))
        back = st.SubjectTrack.from_dict(t.to_dict())
        self.assertTrue(back.person)
        self.assertAlmostEqual(back.focus_x, 0.4)
        self.assertAlmostEqual(back.focus_y, 0.15)
        old = t.to_dict()
        for name in ("person", "focus_x", "focus_y"):
            old.pop(name)
        self.assertFalse(st.SubjectTrack.from_dict(old).person)


class FramingTests(unittest.TestCase):
    def test_cover_scale(self):
        self.assertAlmostEqual(st.cover_scale_percent(clip(), media(), 1920, 1080), 100.0, 3)
        self.assertAlmostEqual(st.cover_scale_percent(clip(), media(), 1080, 1920), 316.05, 1)

    def test_centred_subject_does_not_move(self):
        scale, points = st.frame_on_subject(track_at(0.5, 0.5), clip(), media(), 1920, 1080, 1.5)
        self.assertAlmostEqual(scale, 150.0)
        self.assertEqual(len(points), 2)
        self.assertTrue(all(abs(x) < 0.01 and abs(y) < 0.01 for _t, x, y in points))

    def test_subject_is_centred_and_never_shows_borders(self):
        for cx, zoom in ((0.6, 1.5), (0.95, 1.5), (0.05, 2.0)):
            scale, points = st.frame_on_subject(track_at(cx, 0.5), clip(), media(), 1920, 1080, zoom)
            shown_w = 1920 * scale / 100
            limit = (shown_w - 1920) / 2
            for _t, x, _y in points:
                self.assertLessEqual(abs(x), limit + 1e-6)
            wanted = -(cx - 0.5) * shown_w
            expected = max(-limit, min(limit, wanted))
            self.assertAlmostEqual(points[len(points) // 2][1], expected, delta=0.5)

    def test_no_zoom_same_ratio_cannot_move(self):
        scale, points = st.frame_on_subject(track_at(0.8, 0.5), clip(), media(), 1920, 1080, 1.0)
        self.assertAlmostEqual(scale, 100.0)
        self.assertTrue(all(abs(x) < 1e-6 for _t, x, _y in points))

    def test_vertical_project_pans_without_zoom(self):
        scale, points = st.frame_on_subject(track_at(0.8, 0.5), clip(), media(), 1080, 1920, 1.0)
        self.assertAlmostEqual(scale, 316.05, 1)
        shown_w = 1920 * scale / 100 * 1080 / 1920 * 1920 / 1080  # 16:9 affiché
        self.assertLess(points[0][1], -500)

    def test_person_face_is_placed_above_centre(self):
        t = track_at(0.5, 0.5, person=True, focus=(0.5, 0.25), h=0.6)
        _scale, points = st.frame_on_subject(t, clip(), media(), 1920, 1080, 2.0)
        # visage à y = 0.2 + 0.6 × 0.25 = 0.35 de la source -> au-dessus du centre du cadre
        shown_h = 1080 * 2.0
        face_y = (0.35 - 0.5) * shown_h + points[0][2]
        self.assertAlmostEqual(face_y, (st.PERSON_FOCUS_HEIGHT - 0.5) * 1080, delta=1.0)

    def test_moving_subject_keyframes_bounded(self):
        dur = 10_000_000
        samples = tuple(st.SubjectSample(t, 0.3 + 0.3 * np.sin(t / 700_000) - 0.05, 0.4, 0.1, 0.2)
                        for t in range(0, dur + 1, 1_000_000 // 24))
        tr = st.SubjectTrack("k", 0, samples)
        _scale, points = st.frame_on_subject(tr, clip(dur), media(dur=dur), 1920, 1080, 1.5)
        self.assertLessEqual(len(points), st.MAX_KEYFRAMES)
        self.assertEqual(points[0][0], 0)
        self.assertEqual(points[-1][0], dur)


class ExportCropTests(unittest.TestCase):
    def _clip_with_motion(self, scale=150.0, rotation=0.0):
        from cuvio.core.keyframes import PropertyKeyframe
        c = clip()
        c.scale_percent = scale
        c.rotation_degrees = rotation
        c.property_keyframes["position_x"] = [
            PropertyKeyframe(i * 50_000, float((i % 7) * 40 - 120), "linear") for i in range(70)
        ]
        return c

    def test_filter_only_when_cover(self):
        from cuvio.engines.export_engine import _follow_crop_filter
        c = self._clip_with_motion()
        self.assertTrue(_follow_crop_filter(c, media(), 1280, 720, 1.5, c.transform_keyframes))
        self.assertEqual(_follow_crop_filter(c, media(), 1280, 720, 0.9, c.transform_keyframes), "")
        r = self._clip_with_motion(rotation=10.0)
        self.assertEqual(_follow_crop_filter(r, media(), 1280, 720, 1.5, r.transform_keyframes), "")

    def test_real_ffmpeg_accepts_crop(self):
        from cuvio.engines.export_engine import _follow_crop_filter
        c = self._clip_with_motion()
        graph = _follow_crop_filter(c, media(), 640, 360, 1.5, c.transform_keyframes)
        result = subprocess.run(
            ["ffmpeg", "-v", "error", "-f", "lavfi", "-i", "testsrc2=s=640x360:r=30:d=3",
             "-vf", graph, "-f", "rawvideo", "-pix_fmt", "rgba", "-"], capture_output=True)
        self.assertEqual(result.returncode, 0, result.stderr[-400:])
        self.assertEqual(len(result.stdout), 90 * 640 * 360 * 4)


class AnalysisSourceTests(unittest.TestCase):
    def test_light_source_is_read_directly(self):
        src = analysis_source.analysis_input(media(1280, 720, "h264"), 640)
        self.assertFalse(src.proxy)
        self.assertFalse(src.hardware)

    def test_heavy_source_uses_proxy_or_hardware(self):
        heavy = media(3840, 2160, "hevc")
        with mock.patch.object(analysis_source, "cached_preview_proxy", return_value=None):
            src = analysis_source.analysis_input(heavy, 640)
        self.assertFalse(src.proxy)
        self.assertTrue(src.hardware)
        self.assertEqual(src.input_args()[:2], ["-hwaccel", "auto"])
        self.assertEqual(src.input_args(False)[0], "-i")
        with mock.patch.object(analysis_source, "cached_preview_proxy",
                               return_value=Path("/tmp/p.preview.mp4")):
            src = analysis_source.analysis_input(heavy, 640)
        self.assertTrue(src.proxy)
        self.assertEqual(src.path, "/tmp/p.preview.mp4")

    def test_portrait_proxy_too_small_for_tracking(self):
        portrait = media(2160, 3840, "hevc")
        with mock.patch.object(analysis_source, "cached_preview_proxy",
                               return_value=Path("/tmp/p.preview.mp4")):
            src = analysis_source.analysis_input(portrait, 910)
        self.assertFalse(src.proxy)


class ServiceTrackingTests(unittest.TestCase):
    def test_object_tracked_until_it_leaves(self):
        import cv2
        from cuvio.services.subject_tracking_service import SubjectTrackingService

        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "obj.mp4"
            rng = np.random.default_rng(3)
            background = rng.integers(60, 120, (360, 640, 3), dtype=np.uint8)
            frames = []
            for i in range(90):  # 3 s à 30 i/s ; le carré sort à droite vers 2,5 s
                f = background.copy()
                x = 100 + i * 7
                cv2.rectangle(f, (x, 150), (x + 60, 210), (20, 200, 240), -1)
                cv2.circle(f, (x + 30, 180), 12, (200, 30, 30), -1)
                frames.append(f)
            raw = np.stack(frames).tobytes()
            subprocess.run(["ffmpeg", "-v", "error", "-y", "-f", "rawvideo", "-pix_fmt", "bgr24",
                            "-s", "640x360", "-r", "30", "-i", "-", "-pix_fmt", "yuv420p",
                            str(path)], input=raw, check=True)
            m = media(640, 360, "h264", str(path), 3_000_000)
            svc = SubjectTrackingService(cache_root=Path(folder) / "c")
            tr = svc.track(m, clip(3_000_000), 0, (100 / 640, 150 / 360, 60 / 640, 60 / 360))
            self.assertFalse(tr.person)
            for s in tr.samples[:: 6]:
                expected = (100 + s.time_us / 1e6 * 30 * 7 + 30) / 640
                if expected < 0.95:
                    self.assertAlmostEqual(s.cx, expected, delta=0.03)
            self.assertTrue(tr.lost_after)
            self.assertLess(tr.end_us, 2_900_000)


if __name__ == "__main__":
    unittest.main()
