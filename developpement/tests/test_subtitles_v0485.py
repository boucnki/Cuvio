"""V0.4.8.5 — consolidation des sous-titres."""
from __future__ import annotations

import os
import random
import shutil
import subprocess
import tempfile
import time
import unittest
from fractions import Fraction
from pathlib import Path
from unittest import mock

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtWidgets import QApplication

from cuvio.core.models import Project, SubtitleCue, SubtitleWord
from cuvio.core.subtitle_styles import subtitle_style_definition
from cuvio.engines import subtitle_render as sr
from cuvio.services import subtitle_service as ss


def _words(start_us: int, texts: list[str], step: int = 230_000) -> list[SubtitleWord]:
    return [
        SubtitleWord(text, start_us + index * step, start_us + (index + 1) * step)
        for index, text in enumerate(texts)
    ]


def _project(fps=(30, 1), size=(1080, 1920), effect="karaoke") -> Project:
    project = Project()
    project.settings.width, project.settings.height = size
    project.settings.fps_numerator, project.settings.fps_denominator = fps
    definition = subtitle_style_definition("karaoke")
    for key, value in definition.track_values().items():
        setattr(project.subtitle_track, key, value)
    project.subtitle_track.style = definition.title_style()
    project.subtitle_track.burn_in = True
    project.subtitle_track.word_effect = effect
    project.subtitle_track.clamp()
    texts = ["Salut", "tout", "le", "monde"]
    project.subtitles = [
        SubtitleCue(0, 1_010_000, " ".join(texts), words=_words(10_000, texts)),
        SubtitleCue(1_300_000, 2_300_000, "deux mots", words=_words(1_300_000, ["deux", "mots"], 400_000)),
    ]
    return project


class FrameGridTests(unittest.TestCase):
    def test_every_boundary_is_on_a_frame(self) -> None:
        for fps in ((24, 1), (25, 1), (30000, 1001), (50, 1), (60, 1)):
            for effect in ("none", "karaoke", "typewriter"):
                with self.subTest(fps=fps, effect=effect):
                    project = _project(fps=fps, effect=effect)
                    frame = Fraction(1_000_000 * fps[1], fps[0])
                    layers = sr.renderable_subtitle_titles(project)
                    for layer in layers:
                        for value in (layer.timeline_start_us, layer.timeline_end_us):
                            frames = round(Fraction(value) / frame)
                            self.assertEqual(round(frames * frame), value)
                        self.assertGreater(layer.duration_us, 0)
                    by_cue: dict[str, list] = {}
                    for layer in layers:
                        by_cue.setdefault(sr.subtitle_cue_id(layer.id), []).append(layer)
                    for cue_layers in by_cue.values():
                        for a, b in zip(cue_layers, cue_layers[1:]):
                            self.assertEqual(a.timeline_end_us, b.timeline_start_us)

    def test_player_and_export_agree_on_every_frame(self) -> None:
        project = _project(fps=(24, 1))
        layers = sr.renderable_subtitle_titles(project)
        frame = Fraction(1_000_000, 24)
        for index in range(60):
            position = round(index * frame)
            exported = [l.id for l in layers if l.timeline_start_us <= position < l.timeline_end_us]
            shown = [l.id for l in sr.active_subtitle_titles(project, position)]
            self.assertEqual(shown, exported, position)


class ThousandsOfCuesTests(unittest.TestCase):
    def test_lookup_is_fast_and_matches_a_full_scan(self) -> None:
        project = _project(effect="none")
        rng = random.Random(4)
        cues = []
        for index in range(6000):
            start = index * 800_000 + rng.randint(0, 200_000)
            cues.append(SubtitleCue(start, start + rng.randint(300_000, 1_500_000), f"Ligne {index}"))
        project.subtitles = cues
        positions = [rng.randint(0, 6000 * 800_000) for _ in range(300)]
        started = time.perf_counter()
        shown = [{l.id for l in sr.active_subtitle_titles(project, p)} for p in positions]
        per_call_ms = (time.perf_counter() - started) * 1000 / len(positions)
        layers = sr.renderable_subtitle_titles(project)
        for position, ids in zip(positions, shown):
            expected = {l.id for l in layers if l.timeline_start_us <= position < l.timeline_end_us}
            self.assertEqual(ids, expected)
        self.assertLess(per_call_ms, 25)
        nearby = sr.nearby_subtitle_titles(project, positions[0], limit=5)
        self.assertEqual(len(nearby), 5)
        self.assertTrue(all(l.timeline_end_us > positions[0] for l in nearby))


class SubtitleFileTests(unittest.TestCase):
    def test_tolerant_srt(self) -> None:
        cues = ss.parse_srt(
            "﻿1\r\n00:00:01,000 --> 00:00:02.500\r\n<i>Bonjour</i> {\\an8}tout\r\n\r\n"
            "pas un timecode\r\nbla\r\n\r\n"
            "00:00:03,000 --> 00:00:04,000 X1:10\nsans numéro\ndeux lignes\n\n"
            "4\n00:00:05,000 --> 00:00:04,000\nà l’envers\n"
        )
        self.assertEqual([c.text for c in cues], ["Bonjour tout", "sans numéro\ndeux lignes"])
        self.assertEqual(cues[0].end_us, 2_500_000)
        with self.assertRaises(ss.SubtitleFormatError):
            ss.parse_srt("rien d'utile")

    def test_webvtt_read_write(self) -> None:
        source = (
            "WEBVTT - essai\n\nNOTE commentaire\nsur deux lignes\n\nSTYLE\n::cue { color: red }\n\n"
            "intro\n00:01.000 --> 00:02.000 align:start position:10%\n<v Clément>Salut &amp; <c.jaune>bienvenue</c>\n\n"
            "01:00:00.000 --> 01:00:01.500\n<00:00:00.500>deux\nlignes\n"
        )
        cues = ss.parse_vtt(source)
        self.assertEqual(cues[0].text, "Salut & bienvenue")
        self.assertEqual((cues[0].start_us, cues[0].end_us), (1_000_000, 2_000_000))
        self.assertEqual(cues[1].start_us, 3_600_000_000)
        self.assertEqual(cues[1].text, "deux\nlignes")
        text = ss.serialize_vtt([SubtitleCue(0, 1_234_000, "a < *b*")])
        self.assertTrue(text.startswith("WEBVTT\n\n00:00:00.000 --> 00:00:01.234\na &lt; b"))
        with tempfile.TemporaryDirectory() as directory:
            path = ss.save_subtitles(Path(directory) / "x.vtt", cues)
            # V0.13.4 : une ligne par sous-titre dans les fichiers.
            self.assertEqual([c.text for c in ss.load_subtitles(path)],
                             [c.text.replace("\n", " ") for c in cues])
            srt = ss.save_subtitles(Path(directory) / "y.srt", cues)
            self.assertEqual([c.start_us for c in ss.load_subtitles(srt)], [c.start_us for c in cues])
            disguised = Path(directory) / "z.txt"
            disguised.write_text(source, encoding="utf-8")
            self.assertEqual(len(ss.load_subtitles(disguised)), 2)


class FontAndCacheTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.app = QApplication.instance() or QApplication([])

    def test_missing_font_falls_back_and_is_reported(self) -> None:
        from cuvio.ui.subtitle_style_gallery import SubtitleStyleGallery

        project = _project()
        project.subtitle_track.style.font_family = "Police Introuvable 123"
        layer = sr.subtitle_title_layer(project, project.subtitles[0])
        self.assertEqual(layer.style.font_family, sr.FALLBACK_SUBTITLE_FONT)
        gallery = SubtitleStyleGallery()
        gallery.set_project(project)
        self.assertIn("Police Introuvable 123", gallery.state_label.text())
        project.subtitle_track.style.font_family = "Heebo"
        self.assertEqual(sr.subtitle_title_layer(project, project.subtitles[0]).style.font_family, "Heebo")

    def test_texture_cache_respects_a_disk_budget(self) -> None:
        from cuvio.core.models import TitleClip
        from cuvio.services.title_texture_cache import RenderedTitleTexture, TitleTextureCache

        class Renderer:
            identity = "budget-test"

            def render(self, title, settings):
                return RenderedTitleTexture(64, 64, os.urandom(64 * 64 * 4), "test")

        with tempfile.TemporaryDirectory() as directory:
            cache = TitleTextureCache(directory, Renderer(), max_entries=100)
            cache.max_bytes = 3 * 20_000
            for index in range(8):
                cache.descriptor(TitleClip(id=str(index), text=f"t{index}"), Project().settings)
            cache.wait_pruned()  # V1.9.0 : élagué par un fil à part
            pngs = list(Path(directory).glob("*.png"))
            self.assertLessEqual(sum(p.stat().st_size for p in pngs), 3 * 20_000)
            self.assertGreaterEqual(len(pngs), 1)


@unittest.skipUnless(shutil.which("ffmpeg") and shutil.which("ffprobe"), "FFmpeg requis")
class BurnedExportTests(unittest.TestCase):
    """Real exports: vertical, 24 and 60 fps, strip-sized subtitle track."""

    @classmethod
    def setUpClass(cls) -> None:
        cls.app = QApplication.instance() or QApplication([])

    def _export(self, fps: tuple[int, int]):
        import numpy as np

        from cuvio.core.models import MediaAsset, TimelineClip
        from cuvio.engines.export_engine import ExportEngine, ExportSettings
        from cuvio.infrastructure.ffmpeg_tools import FFmpegTools
        from cuvio.services.title_texture_cache import (
            QtTitleTextureRenderer, SoftEffectsTitleRenderer, TitleTextureCache,
        )

        directory = Path(tempfile.mkdtemp())
        rate = f"{fps[0]}/{fps[1]}"
        source = directory / "black.mp4"
        subprocess.run(
            ["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i",
             f"color=c=black:s=360x640:r={rate}:d=2.4", "-c:v", "libx264",
             "-pix_fmt", "yuv420p", str(source)],
            check=True,
        )
        project = _project(fps=fps, size=(360, 640))
        project.media = {"m": MediaAsset(
            id="m", source_path=str(source), filename=source.name, duration_us=2_400_000,
            width=360, height=640, fps_numerator=fps[0], fps_denominator=fps[1],
            video_codec="h264", has_audio=False,
        )}
        project.timeline.clips = [TimelineClip(
            id="c", media_id="m", timeline_start_us=0, source_in_us=0,
            source_out_us=2_400_000, track=0,
        )]
        cache = TitleTextureCache(directory / "textures", SoftEffectsTitleRenderer(QtTitleTextureRenderer()))
        engine = ExportEngine(FFmpegTools.locate(), cache)
        engine.subtitle_track_cache.root = directory / "tracks"
        settings = ExportSettings(
            key="t", label="t", description="", width=360, height=640,
            fps_numerator=fps[0], fps_denominator=fps[1], audio_sample_rate=48_000,
            preset="ultrafast", crf=12,
        )
        output = directory / "out.mp4"
        engine.export(project, output, settings=settings)
        band = engine.subtitle_track_cache.band_for(engine._subtitle_track_video)
        frames = {}
        for seconds in (0.12, 0.5, 0.75, 1.6):
            raw = subprocess.run(
                ["ffmpeg", "-v", "error", "-ss", f"{seconds}", "-i", str(output),
                 "-frames:v", "1", "-f", "rawvideo", "-pix_fmt", "rgb24", "-"],
                capture_output=True, check=True,
            ).stdout
            frames[seconds] = np.frombuffer(raw, np.uint8).reshape(640, 360, 3)
        return project, cache, band, frames

    def _bright_box(self, image):
        import numpy as np

        ys, xs = np.nonzero(image.max(axis=2) > 140)
        return (xs.min(), ys.min(), xs.max(), ys.max()) if len(xs) else None

    def test_vertical_export_matches_player_at_24_and_60_fps(self) -> None:
        import numpy as np
        from PySide6.QtGui import QImage

        for fps in ((24, 1), (60, 1)):
            with self.subTest(fps=fps):
                project, cache, band, frames = self._export(fps)
                self.assertIsNotNone(band)
                self.assertLess(band["height"], 640 * 0.5)  # strip, not full frame
                for seconds, image in frames.items():
                    position = round(seconds * 1_000_000)
                    layer, = sr.active_subtitle_titles(project, position)
                    descriptor = cache.descriptor(layer, project.settings)
                    texture = QImage(str(descriptor.path)).convertToFormat(QImage.Format.Format_RGBA8888)
                    expected = np.frombuffer(texture.constBits(), np.uint8).reshape(
                        texture.height(), texture.bytesPerLine()
                    )[:, : texture.width() * 4].reshape(texture.height(), texture.width(), 4)
                    canvas = np.zeros((640, 360, 3), np.float32)
                    x = round((360 - descriptor.width) / 2 + layer.position_x)
                    y = round((640 - descriptor.height) / 2 + layer.position_y)
                    alpha = expected[:, :, 3:4] / 255.0
                    region = canvas[y:y + descriptor.height, max(0, x):x + descriptor.width]
                    crop = expected[: region.shape[0], max(0, -x): max(0, -x) + region.shape[1]]
                    region[:] = crop[:, :, :3] * 1.0 + region * (1 - crop[:, :, 3:4] / 255.0)
                    want = self._bright_box(canvas.astype(np.uint8))
                    got = self._bright_box(image)
                    self.assertIsNotNone(got, seconds)
                    for a, b in zip(want, got):
                        self.assertLessEqual(abs(int(a) - int(b)), 3, (fps, seconds, want, got))
                # The karaoke pill moved between 0.12 s and 0.5 s.
                self.assertFalse(np.array_equal(frames[0.12], frames[0.5]))


if __name__ == "__main__":
    unittest.main()
