"""V0.6.0 — richer exports: presets, quality, codecs, shapes, part of the montage."""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import tempfile
import unittest
from dataclasses import replace
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from cuvio.core.models import MediaAsset, Project, SubtitleCue, SubtitleWord, TimelineClip
from cuvio.engines import export_presets as ep
from cuvio.engines.export_engine import (
    ExportEngine,
    ExportSettings,
    _video_post_lines,
    export_profiles,
)

ALL = {name: name for name in ("libx264", "libx265", "prores_ks", "dnxhd", "gif",
                               "libmp3lame", "aac", "pcm_s16le")}
GPU = dict(ALL, h264_hw="h264_nvenc", hevc_hw="hevc_nvenc")
CPU = dict(ALL, h264_hw=None, hevc_hw=None)


def project(width=1920, height=1080, seconds=10) -> Project:
    p = Project()
    p.settings.width, p.settings.height = width, height
    p.settings.fps_numerator, p.settings.fps_denominator = 30, 1
    p.media = {"m": MediaAsset(
        id="m", source_path="/nonexistent.mp4", filename="a.mp4",
        duration_us=seconds * 1_000_000, width=width, height=height,
        fps_numerator=30, fps_denominator=1, video_codec="h264", has_audio=True)}
    p.timeline.clips = [TimelineClip(id="c", media_id="m", timeline_start_us=0,
                                     source_in_us=0, source_out_us=seconds * 1_000_000,
                                     track=0)]
    return p


class FrameTests(unittest.TestCase):
    def test_output_frame_follows_project_orientation(self):
        self.assertEqual(ep.output_frame("project", 1080, 1280, 720), (1920, 1080))
        self.assertEqual(ep.output_frame("project", 1080, 720, 1280), (1080, 1920))
        self.assertEqual(ep.output_frame("project", 0, 1281, 721), (1280, 720))
        self.assertEqual(ep.output_frame("9:16", 1080, 1920, 1080), (1080, 1920))
        self.assertEqual(ep.output_frame("1:1", 1080, 1920, 1080), (1080, 1080))

    def test_composition_keeps_project_shape(self):
        # 16:9 into 9:16: fit inside (bars / blur) or cover (crop).
        self.assertEqual(ep.composition_frame(1080, 1920, 1920, 1080, "contain"), (1080, 608))
        self.assertEqual(ep.composition_frame(1080, 1920, 1920, 1080, "blur"), (1080, 608))
        self.assertEqual(ep.composition_frame(1080, 1920, 1920, 1080, "crop"), (3414, 1920))
        self.assertEqual(ep.composition_frame(1920, 1080, 1920, 1080, "crop"), (1920, 1080))


class SettingsTests(unittest.TestCase):
    def test_default_preset_matches_previous_export(self):
        p = project()
        settings = ep.build_export_settings(p, ep.ExportChoice(), CPU)
        old = export_profiles(p)[0]
        self.assertEqual((settings.width, settings.height), (old.width, old.height))
        self.assertEqual((settings.preset, settings.crf), (old.preset, old.crf))
        self.assertEqual(settings.video_encoder, "libx264")
        self.assertEqual((settings.final_width, settings.final_height), (1920, 1080))
        self.assertFalse(settings.has_range)

    def test_every_preset_builds(self):
        p = project()
        for preset in ep.PRESETS:
            settings = ep.build_export_settings(p, ep.ExportChoice(preset=preset.key), GPU)
            self.assertIn(settings.container, ep.CONTAINERS[settings.video_codec])
            self.assertEqual(settings.width % 2, 0)
            self.assertEqual(settings.final_height % 2, 0)

    def test_graphics_card_used_only_when_it_works(self):
        p = project()
        self.assertEqual(ep.build_export_settings(p, ep.ExportChoice(), GPU).video_encoder,
                         "h264_nvenc")
        self.assertEqual(ep.build_export_settings(p, ep.ExportChoice(), CPU).video_encoder,
                         "libx264")
        forced = ep.build_export_settings(p, ep.ExportChoice(hardware=False), GPU)
        self.assertEqual(forced.video_encoder, "libx264")
        self.assertEqual(ep.software_fallback(
            ep.build_export_settings(p, ep.ExportChoice(preset="archive"), GPU)).video_encoder,
            "libx265")

    def test_vertical_preset_blurs_a_horizontal_project(self):
        settings = ep.build_export_settings(project(), ep.ExportChoice(preset="vertical"), CPU)
        self.assertEqual((settings.final_width, settings.final_height), (1080, 1920))
        self.assertEqual((settings.width, settings.height), (1080, 608))
        self.assertEqual(settings.fit_mode, "blur")
        lines = "\n".join(_video_post_lines(settings, "v"))
        self.assertIn("boxblur", lines)
        self.assertTrue(lines.rstrip().endswith("[vout]"))

    def test_target_size_gives_a_bitrate_under_the_limit(self):
        p = project(seconds=120)
        settings = ep.build_export_settings(p, ep.ExportChoice(preset="discord"), CPU)
        self.assertEqual((settings.final_width, settings.final_height), (1280, 720))
        total_bits = (settings.target_bitrate_kbps + 128) * 1024 * 120
        self.assertLess(total_bits / 8, 10 * 1024 * 1024)
        size, exact = ep.estimate_size_bytes(settings, settings.duration_us(p))
        self.assertTrue(exact)
        self.assertLessEqual(size, 10 * 1024 * 1024)
        args = ep.video_encoder_arguments(settings)
        self.assertIn("-b:v", args)
        self.assertNotIn("-crf", args)

    def test_part_of_the_montage(self):
        p = project()
        settings = ep.build_export_settings(
            p, ep.ExportChoice(range_start_us=2_000_000, range_end_us=5_000_000), CPU)
        self.assertEqual(settings.duration_us(p), 3_000_000)
        self.assertIn("trim=start=2.000000:end=5.000000", "\n".join(_video_post_lines(settings, "v")))
        whole = ep.build_export_settings(
            p, ep.ExportChoice(range_start_us=0, range_end_us=10_000_000), CPU)
        self.assertFalse(whole.has_range)
        inverted = ep.build_export_settings(
            p, ep.ExportChoice(range_start_us=6_000_000, range_end_us=5_000_000), CPU)
        self.assertFalse(inverted.has_range)

    def test_resolution_and_fps_overrides(self):
        settings = ep.build_export_settings(
            project(), ep.ExportChoice(resolution="720", fps="60"), CPU)
        self.assertEqual((settings.final_width, settings.final_height), (1280, 720))
        self.assertEqual(settings.fps_numerator, 60)

    def test_codec_arguments(self):
        p = project()
        nv = ep.build_export_settings(p, ep.ExportChoice(preset="archive"), GPU)
        args = ep.video_encoder_arguments(nv)
        self.assertEqual(args[:2], ["-c:v", "hevc_nvenc"])
        self.assertIn("-cq", args)
        self.assertIn("hvc1", args)
        prores = ep.build_export_settings(p, ep.ExportChoice(preset="prores"), GPU)
        self.assertEqual(ep.pixel_format(prores), "yuv422p10le")
        self.assertEqual(prores.audio_codec, "pcm_s16le")
        mp3 = ep.build_export_settings(p, ep.ExportChoice(preset="mp3"), dict(CPU, libmp3lame=None))
        self.assertEqual((mp3.audio_codec, mp3.container), ("aac", "m4a"))

    def test_preview_settings_unchanged(self):
        settings = ExportSettings(key="composite_preview", label="", description="",
                                  width=640, height=360, fps_numerator=30, fps_denominator=1,
                                  audio_sample_rate=48000, preset="ultrafast", crf=28)
        self.assertEqual(_video_post_lines(settings, "x"), ["[x]null[vout]"])
        self.assertEqual(ep.video_encoder_arguments(settings),
                         ["-c:v", "libx264", "-preset", "ultrafast", "-crf", "28"])


class DialogHelpersTests(unittest.TestCase):
    def test_parse_timecode(self):
        from cuvio.ui.export_dialog import parse_timecode, short_time

        self.assertEqual(parse_timecode("83"), 83_000_000)
        self.assertEqual(parse_timecode("1:23,5"), 83_500_000)
        self.assertEqual(parse_timecode("01:02:03"), 3_723_000_000)
        self.assertIsNone(parse_timecode("abc"))
        self.assertEqual(parse_timecode(short_time(83_450_000)), 83_450_000)

    def test_sidecar_follows_the_part(self):
        from PySide6.QtWidgets import QApplication

        QApplication.instance() or QApplication([])
        from cuvio.ui.export_dialog import ExportDialog

        p = project()
        p.subtitles = [
            SubtitleCue(1_000_000, 2_000_000, "avant"),
            SubtitleCue(3_000_000, 4_500_000, "dans la zone",
                        words=[SubtitleWord("dans", 3_000_000, 3_500_000)]),
        ]
        dialog = ExportDialog.__new__(ExportDialog)
        dialog.project = p
        dialog._export_settings = ep.build_export_settings(
            p, ep.ExportChoice(range_start_us=2_500_000, range_end_us=4_000_000), CPU)
        cues = ExportDialog.sidecar_cues(dialog)
        self.assertEqual([(c.start_us, c.end_us, c.text) for c in cues],
                         [(500_000, 1_500_000, "dans la zone")])
        self.assertEqual(cues[0].words[0].start_us, 500_000)
        self.assertEqual(p.subtitles[1].start_us, 3_000_000)  # project untouched


@unittest.skipUnless(shutil.which("ffmpeg") and shutil.which("ffprobe"), "FFmpeg requis")
class RealExportTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.directory = Path(tempfile.mkdtemp(prefix="cutdeck_v060_"))
        cls.source = cls.directory / "src.mp4"
        subprocess.run(
            ["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i",
             "testsrc2=s=320x180:r=30:d=3", "-f", "lavfi", "-i", "sine=f=440:d=3",
             "-c:v", "libx264", "-pix_fmt", "yuv420p", "-c:a", "aac", "-shortest",
             str(cls.source)], check=True)

    def _project(self):
        p = project(320, 180, 3)
        p.media = {"m": MediaAsset(
            id="m", source_path=str(self.source), filename="src.mp4",
            duration_us=3_000_000, width=320, height=180, fps_numerator=30,
            fps_denominator=1, video_codec="h264", has_audio=True)}
        return p

    def _probe(self, path):
        out = subprocess.run(["ffprobe", "-v", "error", "-show_streams", "-show_format",
                              "-of", "json", str(path)], capture_output=True, text=True).stdout
        return json.loads(out)

    def test_vertical_part_and_wav(self):
        p = self._project()
        settings = ep.build_export_settings(
            p, ep.ExportChoice(preset="vertical", resolution="480",
                               range_start_us=1_000_000, range_end_us=2_500_000), CPU)
        out = self.directory / "v.mp4"
        ExportEngine().export(p, out, settings=settings)
        info = self._probe(out)
        video = [s for s in info["streams"] if s["codec_type"] == "video"][0]
        self.assertEqual((video["width"], video["height"]), (480, 854))
        self.assertAlmostEqual(float(info["format"]["duration"]), 1.5, delta=0.15)
        wav = ep.build_export_settings(p, ep.ExportChoice(preset="wav"), CPU)
        out = self.directory / "a.wav"
        ExportEngine().export(p, out, settings=wav)
        streams = self._probe(out)["streams"]
        self.assertEqual([s["codec_name"] for s in streams], ["pcm_s16le"])

    def test_graphics_card_failure_falls_back(self):
        p = self._project()
        settings = replace(ep.build_export_settings(p, ep.ExportChoice(), CPU),
                           video_encoder="h264_nvenc_absent")
        out = self.directory / "fb.mp4"
        # An unknown encoder is not « hardware »: the error is reported.
        from cuvio.core.exceptions import ExportError
        with self.assertRaises(ExportError):
            ExportEngine().export(p, out, settings=settings)


if __name__ == "__main__":
    unittest.main()
