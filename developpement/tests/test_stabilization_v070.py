"""V0.7.0 — video stabilisation: maths, model, render filters, real export."""
from __future__ import annotations

import math
import os
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from cuvio.core.models import MediaAsset, Project, TimelineClip
from cuvio.engines.ai import stabilization as st


def analysis(dx, dy=None, da=None, step=33_333):
    n = len(dx)
    return st.MotionAnalysis(480, 270, tuple(i * step for i in range(n)), tuple(dx),
                             tuple(dy or [0.0] * n), tuple(da or [0.0] * n))


class MathTests(unittest.TestCase):
    def test_still_camera_needs_nothing(self):
        a = analysis([0.0] * 90)
        self.assertEqual(st.automatic_zoom(a, "forte"), 1.0)
        plan = st.stabilization_plan(a, "forte", 1.0)
        self.assertTrue(all(abs(v) < 1e-9 for v in plan.cx))
        self.assertFalse(plan.uses_rotation)

    def test_steady_pan_is_kept(self):
        plan = st.stabilization_plan(analysis([3.0] * 300), "douce", 1.05)
        middle = plan.cx[100:200]
        self.assertLess(max(abs(v) for v in middle) * 480, 0.5)

    def test_jitter_is_cancelled(self):
        jitter = [6.0 * (1 if i % 2 else -1) for i in range(120)]
        a = analysis(jitter)
        zoom = st.automatic_zoom(a, "douce")
        self.assertGreater(zoom, 1.0)
        self.assertLessEqual(zoom, st.STABILIZE_MODES["douce"]["max_zoom"] + 0.001)
        plan = st.stabilization_plan(a, "douce", zoom)
        path, total = [], 0.0
        for value in jitter:
            total += value
            path.append(total)
        corrected = [p + c * 480 for p, c in zip(path, plan.cx)]
        raw = sum(abs(b - a) for a, b in zip(path, path[1:]))
        left = sum(abs(b - a) for a, b in zip(corrected[10:-10], corrected[11:-9]))
        self.assertLess(left, raw / 10)

    def test_corrections_never_show_borders(self):
        big = [40.0 * math.sin(i) for i in range(200)]
        a = analysis(big, big, [0.02 * math.cos(i) for i in range(200)])
        zoom = st.automatic_zoom(a, "douce")
        self.assertEqual(zoom, st.STABILIZE_MODES["douce"]["max_zoom"])  # capped
        plan = st.stabilization_plan(a, "douce", zoom)
        for x, y, ang in zip(plan.cx, plan.cy, plan.ca):
            self.assertTrue(st._fits(x * 480, y * 270, ang, zoom, 480, 270))

    def test_big_movements_still_remove_shake(self):
        """V0.7.1: zoom at its limit (walking, panning) must not cancel the effect."""
        import random

        rng = random.Random(3)
        n = 246
        px = [150 * math.sin(i / 10) + rng.gauss(0, 3) for i in range(n)]
        py = [60 * math.sin(i / 12 + 1) + rng.gauss(0, 3) for i in range(n)]
        pa = [0.03 * math.sin(i / 40) + rng.gauss(0, 0.002) for i in range(n)]
        delta = lambda p: [0.0] + [b - a for a, b in zip(p, p[1:])]  # noqa: E731
        a = analysis(delta(px), delta(py), delta(pa))

        def jitter(path):
            return sum(abs(path[i + 1] - 2 * path[i] + path[i - 1])
                       for i in range(1, len(path) - 1)) / (len(path) - 2)

        for mode in ("douce", "forte"):
            zoom = st.automatic_zoom(a, mode)
            self.assertEqual(zoom, st.STABILIZE_MODES[mode]["max_zoom"])
            plan = st.stabilization_plan(a, mode, zoom)
            fixed = [p + c * 480 for p, c in zip(px, plan.cx)]
            self.assertLess(jitter(fixed), jitter(px) / 4, mode)
            for x, y, ang in zip(plan.cx, plan.cy, plan.ca):
                self.assertTrue(st._fits(x * 480, y * 270, ang, zoom, 480, 270))

    def test_command_lines(self):
        a = analysis([2.0, -2.0] * 30, da=[0.01, -0.01] * 30)
        plan = st.stabilization_plan(a, "douce", 1.08)
        lines = st.command_lines(plan, seek_start_us=500_000, first_us=500_000,
                                 last_us=1_000_000, name="stabp0")
        self.assertTrue(lines[0].startswith("0.0 crop@stabp0 x "))
        self.assertNotIn("rotate@stabp0", lines[0])  # V0.7.2: translation only
        times = [float(line.split()[0]) for line in lines]
        self.assertEqual(times, sorted(times))
        self.assertLess(times[-1], 0.6)
        filters = st.render_filters(plan, "C\\:/x.cmd", "stabp0")
        self.assertTrue(filters[0].startswith("sendcmd=f='C\\:/x.cmd'"))
        self.assertTrue(filters[-1].startswith("crop@stabp0=w=trunc(iw/1.0800/2)*2"))


class ModelTests(unittest.TestCase):
    def test_roundtrip_and_old_projects(self):
        clip = TimelineClip(id="c", media_id="m", timeline_start_us=0, source_in_us=0,
                            source_out_us=1_000_000)
        self.assertNotIn("stabilize_mode", clip.to_dict())
        clip.stabilize_mode, clip.stabilize_key, clip.stabilize_zoom = "forte", "ab12", 1.12
        back = TimelineClip.from_dict(clip.to_dict())
        self.assertEqual((back.stabilize_mode, back.stabilize_key, back.stabilize_zoom),
                         ("forte", "ab12", 1.12))
        data = clip.to_dict()
        data["stabilize_mode"] = "bizarre"
        self.assertEqual(TimelineClip.from_dict(data).stabilize_mode, "")


def _make_shaky(path: Path) -> None:
    subprocess.run(
        ["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i", "smptehdbars=s=640x360:r=30:d=4",
         "-vf", "drawgrid=w=40:h=40:t=2:c=white,rotate=a='0.02*sin(n*1.1)':c=black,"
         "crop=520:292:x='60+14*sin(n*1.7)+7*sin(n*0.9)':y='34+11*sin(n*2.3)',format=yuv420p",
         "-c:v", "libx264", "-crf", "18", str(path)], check=True)


def _jitter(path: Path, start=None, duration=None) -> float:
    import cv2
    import numpy as np

    command = ["ffmpeg", "-v", "error"]
    if start is not None:
        command += ["-ss", str(start), "-t", str(duration)]
    command += ["-i", str(path), "-vf", "scale=480:270,format=gray", "-f", "rawvideo", "-"]
    frames = np.frombuffer(subprocess.run(command, capture_output=True).stdout,
                           np.uint8).reshape(-1, 270, 480)
    moves = []
    for a, b in zip(frames, frames[1:]):
        p = cv2.goodFeaturesToTrack(a, 200, 0.01, 12)
        q, s, _ = cv2.calcOpticalFlowPyrLK(a, b, p, None)
        k = s.reshape(-1) == 1
        m, _ = cv2.estimateAffinePartial2D(p.reshape(-1, 2)[k], q.reshape(-1, 2)[k])
        moves.append((m[0, 2], m[1, 2]))
    moves = np.array(moves)
    return float(np.abs(np.diff(moves, axis=0)).mean())


def _cv2_available() -> bool:
    try:
        import cv2  # noqa: F401
        return True
    except ImportError:
        return False


@unittest.skipUnless(shutil.which("ffmpeg") and _cv2_available(), "FFmpeg + OpenCV requis")
class RealStabilizationTests(unittest.TestCase):
    def test_analyse_export_and_preview(self):
        from cuvio.engines import export_presets as ep
        from cuvio.engines.export_engine import ExportEngine
        from cuvio.services import stabilization_service as ss
        from cuvio.services.live_preview_service import LivePreviewService

        directory = Path(tempfile.mkdtemp(prefix="cutdeck_stab_"))
        source = directory / "shaky.mp4"
        _make_shaky(source)
        service = ss.shared_service()
        old_root = service.cache_root
        service.cache_root = directory / "cache"
        try:
            media = MediaAsset(id="m", source_path=str(source), filename="shaky.mp4",
                               duration_us=4_000_000, width=520, height=292,
                               fps_numerator=30, fps_denominator=1, video_codec="h264",
                               has_audio=False)
            clip = TimelineClip(id="c", media_id="m", timeline_start_us=0,
                                source_in_us=500_000, source_out_us=3_500_000)
            result, key = service.analyze(media, clip)
            self.assertGreater(len(result.times_us), 100)
            again, key_again = service.analyze(media, clip)  # cache
            self.assertEqual(key, key_again)
            zoom = st.automatic_zoom(result, "forte", clip.source_in_us, clip.source_out_us)
            clip.stabilize_mode, clip.stabilize_key, clip.stabilize_zoom = "forte", key, zoom
            project = Project()
            project.settings.width, project.settings.height = 520, 292
            project.settings.fps_numerator, project.settings.fps_denominator = 30, 1
            project.media = {"m": media}
            project.timeline.clips = [clip]
            cpu = {"libx264": "libx264", "aac": "aac", "h264_hw": None, "hevc_hw": None}
            output = directory / "stable.mp4"
            ExportEngine().export(project, output,
                                  settings=ep.build_export_settings(project, ep.ExportChoice(), cpu))
            before = _jitter(source, 0.5, 3.0)
            after = _jitter(output)
            self.assertLess(after, before / 5, (before, after))

            preview = LivePreviewService()
            prepared = preview.build_video_command(project, 1_000_000, hardware_decode=False,
                                                   end_us=2_000_000)
            command = prepared.command if hasattr(prepared, "command") else prepared[0]
            script = next(a for a in command if str(a).endswith(".ffscript"))
            self.assertIn("sendcmd", Path(script).read_text())
            ss.PREVIEW_BYPASS.add("c")
            try:
                prepared = preview.build_video_command(project, 1_000_000, hardware_decode=False,
                                                       end_us=2_000_000)
                command = prepared.command if hasattr(prepared, "command") else prepared[0]
                script = next(a for a in command if str(a).endswith(".ffscript"))
                self.assertNotIn("sendcmd", Path(script).read_text())
            finally:
                ss.PREVIEW_BYPASS.clear()
        finally:
            service.cache_root = old_root


if __name__ == "__main__":
    unittest.main()
