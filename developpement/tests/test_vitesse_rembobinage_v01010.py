"""V0.10.10 : allonger un clip coupé, inversion par morceaux, modèle."""

from __future__ import annotations

import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

import numpy as np

from cuvio.core.models import MediaAsset, TimelineClip
from cuvio.core.models.timeline import Timeline
from cuvio.core.exceptions import TimelineError
from cuvio.engines.timeline_engine import TimelineEngine

S = 1_000_000


def _ffmpeg() -> str | None:
    try:
        from cuvio.infrastructure.ffmpeg_tools import FFmpegTools

        return FFmpegTools.locate().ffmpeg
    except Exception:  # noqa: BLE001
        return shutil.which("ffmpeg")


class TrimExtendTests(unittest.TestCase):
    def test_extending_start_stops_at_zero_and_previous_clip(self) -> None:
        timeline = Timeline()
        a = TimelineClip(id="a", media_id="m", timeline_start_us=0, source_in_us=0,
                         source_out_us=2 * S)
        b = TimelineClip(id="b", media_id="m", timeline_start_us=3 * S,
                         source_in_us=10 * S, source_out_us=12 * S)
        c = TimelineClip(id="c", media_id="m", timeline_start_us=490_000, track=1,
                         source_in_us=10_740_000, source_out_us=18_980_000)
        timeline.clips += [a, b, c]
        engine = TimelineEngine(timeline)
        # Cas de Clément : clip à 0,49 s, 10,7 s d'image avant -> s'arrête à 0.
        engine.trim_start("c", 5 * S, 30 * S)
        self.assertEqual((c.timeline_start_us, c.source_in_us), (0, 10_250_000))
        engine.trim_start("b", 0, 30 * S)
        self.assertEqual((b.timeline_start_us, b.source_in_us), (2 * S, 9 * S))
        with self.assertRaisesRegex(TimelineError, "touche déjà le clip précédent"):
            engine.trim_start("b", 0, 30 * S)

    def test_extending_end_stops_at_next_clip(self) -> None:
        timeline = Timeline()
        a = TimelineClip(id="a", media_id="m", timeline_start_us=0, source_in_us=0,
                         source_out_us=2 * S)
        b = TimelineClip(id="b", media_id="m", timeline_start_us=3 * S,
                         source_in_us=0, source_out_us=2 * S)
        timeline.clips += [a, b]
        TimelineEngine(timeline).trim_end("a", 30 * S, 30 * S)
        self.assertEqual(a.timeline_end_us, 3 * S)


class ModelTests(unittest.TestCase):
    def test_reverse_of_and_linked_audio_round_trip(self) -> None:
        media = MediaAsset(id="r", source_path="x.mp4", filename="x.mp4", duration_us=S,
                           width=2, height=2, fps_numerator=30,
                           reverse_of={"media_id": "o", "start_us": 1, "end_us": 2})
        self.assertEqual(MediaAsset.from_dict(media.to_dict()).reverse_of,
                         {"media_id": "o", "start_us": 1, "end_us": 2})
        clip = TimelineClip(id="c", media_id="m", timeline_start_us=0, source_in_us=0,
                            source_out_us=S, track=2, linked_video_id="v")
        self.assertEqual(TimelineClip.from_dict(clip.to_dict()).linked_video_id, "v")
        self.assertNotIn("linked_video_id", TimelineClip(
            id="d", media_id="m", timeline_start_us=0, source_in_us=0,
            source_out_us=S).to_dict())


@unittest.skipUnless(_ffmpeg(), "FFmpeg absent")
class ReverseRenderTests(unittest.TestCase):
    def test_chunks_are_reversed_in_order(self) -> None:
        from cuvio.infrastructure.ffprobe_service import FFprobeService
        from cuvio.services import reverse_service

        work = Path(tempfile.mkdtemp())
        source = work / "count.mp4"
        # Image n = gris de niveau 8n : l'ordre se lit dans la luminosité.
        subprocess.run(
            [_ffmpeg(), "-v", "error", "-y", "-f", "lavfi", "-i",
             "color=c=black:s=64x36:r=10:d=5,format=gray,geq=lum='5*N'",
             "-f", "lavfi", "-i", "sine=f=440:d=5",
             "-c:v", "libx264", "-crf", "0", "-pix_fmt", "yuv420p", "-shortest", str(source)],
            check=True,
        )
        media = FFprobeService().probe(source)
        from unittest import mock

        with mock.patch.object(reverse_service, "CHUNK_US", 1_000_000):  # plusieurs morceaux
            out = reverse_service.render_reversed(media, 500_000, 3_500_000, work / "rev.mp4")
        frames = subprocess.run(
            [_ffmpeg(), "-v", "error", "-i", str(out), "-f", "rawvideo", "-pix_fmt", "gray", "-"],
            capture_output=True, check=True,
        ).stdout
        levels = np.frombuffer(frames, np.uint8).reshape(-1, 36 * 64).mean(axis=1)
        indexes = np.round(levels / 5).astype(int)
        self.assertEqual(len(indexes), 30)
        self.assertEqual(list(indexes[:3]), [34, 33, 32])
        self.assertEqual(int(indexes[-1]), 5)
        self.assertTrue(all(x > y for x, y in zip(indexes, indexes[1:])))
        self.assertTrue(FFprobeService().probe(out).has_audio)


if __name__ == "__main__":
    unittest.main()


@unittest.skipUnless(_ffmpeg(), "FFmpeg absent")
class DetachedAudioPreviewTests(unittest.TestCase):
    """V0.10.10.1 : un son détaché (fichier vidéo sur une piste A) ne doit
    pas entrer dans le graphe vidéo du lecteur (« split » sans sortie)."""

    def test_preview_graph_runs(self) -> None:
        from cuvio.core.models import Project
        from cuvio.infrastructure.ffprobe_service import FFprobeService
        from cuvio.services.live_preview_service import LivePreviewService

        work = Path(tempfile.mkdtemp())
        source = work / "v.mp4"
        subprocess.run(
            [_ffmpeg(), "-v", "error", "-y", "-f", "lavfi", "-i", "testsrc2=s=320x180:r=25:d=6",
             "-f", "lavfi", "-i", "sine=f=440:d=6", "-pix_fmt", "yuv420p", "-shortest",
             str(source)], check=True)
        media = FFprobeService().probe(source)
        project = Project()
        project.settings.width, project.settings.height = 320, 180
        project.media[media.id] = media
        # Beaucoup de coupes (entrées partagées par « split ») + deux sons
        # détachés : reproduit le graphe de Clément (V0.10.10).
        start = 0
        for index in range(10):
            project.timeline.clips.append(TimelineClip(
                id=f"v{index}", media_id=media.id, timeline_start_us=start,
                source_in_us=index * 300_000, source_out_us=index * 300_000 + 400_000,
                muted=index in (4, 5)))
            start += 400_000
        project.timeline.clips += [
            TimelineClip(id="s4", media_id=media.id, timeline_start_us=1_600_000,
                         source_in_us=1_200_000, source_out_us=1_500_000, track=2,
                         linked_video_id="v4"),
            TimelineClip(id="s5", media_id=media.id, timeline_start_us=1_900_000,
                         source_in_us=1_400_000, source_out_us=1_900_000, track=2,
                         linked_video_id="v5"),
        ]
        service = LivePreviewService()
        for start in range(0, 3_800_000, 400_000):
            prepared = service.build_video_command(project, start, hardware_decode=False,
                                                   end_us=start + 1_000_000)
            graph = prepared.filter_script_path.read_text(encoding="utf-8")
            command = prepared.command[:-1] + ["-t", "0.1", prepared.command[-1]]
            result = subprocess.run(command, capture_output=True, timeout=60)
            self.assertEqual(result.returncode, 0, result.stderr.decode()[-500:] + graph[:500])
