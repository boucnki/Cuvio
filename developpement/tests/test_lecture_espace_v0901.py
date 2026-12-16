"""V0.9.0.1 : lecture d'un montage coupé et Suppr sur un espace vide."""

from __future__ import annotations

import shutil
import subprocess
import tempfile
import time
import unittest
from pathlib import Path

import numpy as np

from cuvio.core.models import Project, TimelineClip


def _ffmpeg() -> str | None:
    try:
        from cuvio.infrastructure.ffmpeg_tools import FFmpegTools

        return FFmpegTools.locate().ffmpeg
    except Exception:  # noqa: BLE001
        return shutil.which("ffmpeg")


class CutTimelinePlaybackTests(unittest.TestCase):
    """Un clip coupé en morceaux d'une même vidéo (un seul décodeur partagé)
    doit donner sa première image tout de suite, avec les bonnes images."""

    def test_first_frame_is_immediate_and_frames_follow_the_cuts(self) -> None:
        ffmpeg = _ffmpeg()
        if not ffmpeg:
            self.skipTest("FFmpeg introuvable")
        from cuvio.infrastructure.ffprobe_service import FFprobeService
        from cuvio.services.live_preview_service import LivePreviewService

        with tempfile.TemporaryDirectory() as folder:
            source = Path(folder) / "index.mp4"
            # Luminosité = index d'image (pas de 2), 60 s à 30 i/s.
            subprocess.run(
                [ffmpeg, "-v", "error", "-f", "lavfi", "-i",
                 "color=c=black:s=320x180:r=30:d=60,geq=lum='16+mod(N,100)*2':cb=128:cr=128",
                 "-c:v", "libx264", "-preset", "ultrafast", "-qp", "0", "-g", "300",
                 str(source)], check=True)
            media = FFprobeService().probe(source)
            project = Project()
            project.settings.width, project.settings.height = 320, 180
            project.settings.fps_numerator, project.settings.fps_denominator = 30, 1
            project.media[media.id] = media
            # Morceaux contigus dans la source : un seul décodeur partagé.
            # Le dernier commence 40 s plus loin dans la timeline.
            cuts = [(0, 0, 1), (1, 1, 20), (20, 20, 40), (41, 40, 55)]
            for index, (tl, a, b) in enumerate(cuts):
                project.timeline.clips.append(TimelineClip(
                    id=f"c{index}", media_id=media.id, timeline_start_us=tl * 1_000_000,
                    source_in_us=a * 1_000_000, source_out_us=b * 1_000_000, track=0))
            service = LivePreviewService()
            prepared = service.build_video_command(project, 0, hardware_decode=False)
            self.assertIn("concat=n=", prepared.filter_script_path.read_text(encoding="utf-8"))
            started = time.monotonic()
            proc = subprocess.Popen(prepared.command, stdout=subprocess.PIPE,
                                    stderr=subprocess.PIPE)
            size = prepared.frame_size
            first = proc.stdout.read(size)
            first_delay = time.monotonic() - started
            frames = [first] + [proc.stdout.read(size) for _ in range(29)]
            proc.kill()
            proc.wait()
            prepared.filter_script_path.unlink(missing_ok=True)
        self.assertEqual(len(first), size)
        # Avant : l'aperçu décodait jusqu'au dernier morceau avant la 1re image.
        self.assertLess(first_delay, 5.0)
        channels = prepared.bytes_per_pixel
        lum = [np.frombuffer(f, np.uint8).reshape(prepared.height, prepared.width, channels)[90, 160, 0]
               for f in frames if len(f) == size]
        self.assertEqual(len(lum), 30)
        # Images 0 à 29 dans l'ordre (Y = 16 + 2·index, soit ~2,33 niveaux RVB).
        self.assertTrue(all(abs(int(v) - 2 * i * 255 / 219) <= 3 for i, v in enumerate(lum)), lum)


class GapSelectionTests(unittest.TestCase):
    def test_gap_is_found_between_two_clips(self) -> None:
        import os

        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        from PySide6.QtWidgets import QApplication

        app = QApplication.instance() or QApplication([])
        from cuvio.ui.timeline_view import TimelineView

        view = TimelineView()
        project = Project()
        project.timeline.clips.extend([
            TimelineClip(id="a", media_id="m", timeline_start_us=0, source_in_us=0,
                         source_out_us=1_000_000, track=0),
            TimelineClip(id="b", media_id="m", timeline_start_us=2_000_000,
                         source_in_us=0, source_out_us=1_000_000, track=0),
        ])
        view.project = project
        self.assertEqual(view.gap_at(0, 1_500_000), (0, 1_000_000, 2_000_000))
        self.assertIsNone(view.gap_at(0, 500_000))      # dans un clip
        self.assertIsNone(view.gap_at(0, 3_500_000))    # après le dernier clip
        del app

    def test_delete_key_closes_the_selected_gap(self) -> None:
        source = Path(__file__).resolve().parents[2] / "src/cuvio/ui/main_window.py"
        text = source.read_text(encoding="utf-8")
        self.assertIn("self.controller.close_gap(*gap)", text)
        self.assertIn("gapCloseRequested.connect(self.controller.close_gap)", text)


if __name__ == "__main__":
    unittest.main()
