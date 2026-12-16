"""V0.10.7.1 : vidéos tournées, son des deux clips, bordure « Aucune »."""

from __future__ import annotations

import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

from cuvio.core.audio_priority import lower_video_audio_suppression_ranges
from cuvio.core.models import MediaAsset, Project, TimelineClip
from cuvio.infrastructure.ffprobe_service import stream_rotation

S = 1_000_000


def _ffmpeg() -> str | None:
    try:
        from cuvio.infrastructure.ffmpeg_tools import FFmpegTools

        return FFmpegTools.locate().ffmpeg
    except Exception:  # noqa: BLE001
        return shutil.which("ffmpeg")


class RotationTests(unittest.TestCase):
    def test_stream_rotation_reads_display_matrix_and_tag(self) -> None:
        self.assertEqual(stream_rotation({"side_data_list": [{"rotation": -90}]}), 270)
        self.assertEqual(stream_rotation({"side_data_list": [{"rotation": 90}]}), 90)
        self.assertEqual(stream_rotation({"tags": {"rotate": "180"}}), 180)
        self.assertEqual(stream_rotation({}), 0)

    def test_old_project_media_rotation_is_unknown(self) -> None:
        media = MediaAsset(id="m", source_path="x.mp4", filename="x.mp4",
                           duration_us=S, width=1920, height=1080, fps_numerator=30)
        data = media.to_dict()
        self.assertEqual(MediaAsset.from_dict(data).rotation, 0)
        data.pop("rotation")
        self.assertIsNone(MediaAsset.from_dict(data).rotation)

    @unittest.skipUnless(_ffmpeg(), "FFmpeg absent")
    def test_phone_video_probe_and_migration(self) -> None:
        from cuvio.infrastructure.ffprobe_service import FFprobeService
        from cuvio.services.media_rotation import ensure_media_rotation
        from cuvio.services.preview_proxy_service import PreviewProxyService

        work = Path(tempfile.mkdtemp())
        plain, turned = work / "a.mp4", work / "b.mp4"
        subprocess.run([_ffmpeg(), "-v", "error", "-y", "-f", "lavfi", "-i",
                        "testsrc2=s=320x180:r=30:d=0.5", "-pix_fmt", "yuv420p",
                        str(plain)], check=True)
        subprocess.run([_ffmpeg(), "-v", "error", "-y", "-display_rotation:v:0", "90",
                        "-i", str(plain), "-c", "copy", str(turned)], check=True)
        media = FFprobeService().probe(turned)
        self.assertEqual((media.width, media.height, media.rotation), (180, 320, 90))
        # Projet d'avant V0.10.8 : taille brute, rotation inconnue.
        data = media.to_dict()
        data.pop("rotation")
        data["width"], data["height"] = 320, 180
        project = Project()
        old = MediaAsset.from_dict(data)
        project.media[old.id] = old
        self.assertEqual(ensure_media_rotation(project), [old.filename])
        self.assertEqual((old.width, old.height, old.rotation), (180, 320, 90))
        # La voie GPU complète (sans rotation possible) est refusée.
        service = PreviewProxyService(cache_root=work / "cache")
        service._hardware_h264_encoder = lambda: "h264_nvenc"
        with self.assertRaises(RuntimeError):
            service.build_command(old, hardware_decode=True, full_gpu=True)
        plain_media = FFprobeService().probe(plain)
        self.assertNotEqual(service.proxy_path(old), service.proxy_path(
            MediaAsset.from_dict({**old.to_dict(), "rotation": 0})))
        self.assertEqual(plain_media.rotation, 0)


class SoundTests(unittest.TestCase):
    def _project(self, keep: bool) -> tuple[Project, TimelineClip]:
        project = Project()
        for mid in ("a", "b"):
            project.media[mid] = MediaAsset(
                id=mid, source_path=f"{mid}.mp4", filename=f"{mid}.mp4", duration_us=10 * S,
                width=1920, height=1080, fps_numerator=30, has_audio=True)
        low = TimelineClip(id="low", media_id="a", timeline_start_us=0, source_in_us=0,
                           source_out_us=10 * S, track=0)
        top = TimelineClip(id="top", media_id="b", timeline_start_us=2 * S, source_in_us=0,
                           source_out_us=3 * S, track=1, keep_lower_audio=keep)
        project.timeline.clips.extend([low, top])
        return project, low

    def test_upper_clip_replaces_lower_sound_by_default(self) -> None:
        project, low = self._project(False)
        self.assertEqual(lower_video_audio_suppression_ranges(project, low), [(2 * S, 5 * S)])

    def test_both_sounds(self) -> None:
        project, low = self._project(True)
        self.assertEqual(lower_video_audio_suppression_ranges(project, low), [])

    def test_flag_round_trip_and_split(self) -> None:
        clip = TimelineClip(id="c", media_id="m", timeline_start_us=0, source_in_us=0,
                            source_out_us=S, keep_lower_audio=True)
        self.assertTrue(TimelineClip.from_dict(clip.to_dict()).keep_lower_audio)
        self.assertNotIn("keep_lower_audio", TimelineClip(
            id="d", media_id="m", timeline_start_us=0, source_in_us=0,
            source_out_us=S).to_dict())
        other = TimelineClip(id="e", media_id="m", timeline_start_us=0, source_in_us=0,
                             source_out_us=S)
        other.copy_layer_style_from(clip)
        self.assertTrue(other.keep_lower_audio)


if __name__ == "__main__":
    unittest.main()
