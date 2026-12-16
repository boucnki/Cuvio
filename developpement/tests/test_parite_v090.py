"""V0.9.0 : défauts trouvés par le banc de parité lecteur / export.

Le banc complet (fenêtre Cuvio hors écran, 18 scènes) est
``developpement/dev/banc_parite.py`` ; ces tests verrouillent chaque correctif.
"""

from __future__ import annotations

from cuvio.infrastructure.ffmpeg_tools import filter_complex_file_option

import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

import numpy as np

from cuvio.core.models import Project
from cuvio.core.timecode import floor_to_frame, frame_index_at, frame_start_us
from cuvio.engines.render_plan import (
    TitleLayerInput,
    append_title_track_layers,
    canonical_fps_filter,
)
from cuvio.engines.timeline_engine import TimelineEngine
from cuvio.engines.visual_effects import crop_filter
from cuvio.core.models import TimelineClip


def _ffmpeg() -> str | None:
    try:
        from cuvio.infrastructure.ffmpeg_tools import FFmpegTools

        return FFmpegTools.locate().ffmpeg
    except Exception:  # noqa: BLE001
        return shutil.which("ffmpeg")


class FrameGridTests(unittest.TestCase):
    def test_round_trip_on_common_rates(self) -> None:
        for num, den in ((24, 1), (25, 1), (30, 1), (30000, 1001), (24000, 1001), (60, 1)):
            for k in range(0, 20000, 7):
                self.assertEqual(frame_index_at(frame_start_us(k, num, den), num, den), k)

    def test_position_between_two_frames_shows_the_current_one(self) -> None:
        # 1,2667 s à 30 i/s = image 38,001 : le lecteur montrait l'image 39.
        self.assertEqual(frame_index_at(1_266_700, 30), 38)
        self.assertEqual(floor_to_frame(1_266_700, 30), 1_266_667)
        self.assertEqual(floor_to_frame(1_250_000, 30), 1_233_333)
        self.assertEqual(floor_to_frame(0, 30), 0)

    def test_seek_snaps_the_playhead_to_the_frame_grid(self) -> None:
        source = Path(__file__).resolve().parents[2] / "src/cuvio/infrastructure/live_playback_backend.py"
        text = source.read_text(encoding="utf-8")
        self.assertIn("floor_to_frame(target_position", text)


class FilterTests(unittest.TestCase):
    def test_phone_frames_are_sampled_on_the_nearest_slot(self) -> None:
        self.assertIn("round=near", canonical_fps_filter("30/1"))
        self.assertNotIn("round=down", canonical_fps_filter("30/1"))

    def test_crop_rounds_to_the_nearest_pixel(self) -> None:
        clip = TimelineClip(id="c", media_id="m", timeline_start_us=0, source_in_us=0,
                            source_out_us=1_000_000, crop_left_percent=10.0,
                            crop_top_percent=15.0)
        text = crop_filter(clip)
        self.assertIn("exact=1", text)
        self.assertIn("round(ih*0.150000000)", text)
        self.assertNotIn("trunc(", text)

    def test_preview_scalers_match_the_export(self) -> None:
        from cuvio.engines import transition_render
        from cuvio.services import live_preview_service

        for module in (live_preview_service, transition_render):
            self.assertIn("accurate_rnd", module.PREVIEW_SCALE_FLAGS)
            self.assertIn("full_chroma_int", module.PREVIEW_SCALE_FLAGS)
        text = Path(live_preview_service.__file__).read_text(encoding="utf-8")
        self.assertNotIn("flags=fast_bilinear", text)
        self.assertNotIn("\"fast_bilinear\"", text)


class AnimatedTitleExportTests(unittest.TestCase):
    """Un titre « Pop » doit retrouver sa taille normale après l'animation."""

    def _graph(self, effect: str | None) -> tuple[str, Project]:
        project = Project()
        project.settings.width, project.settings.height = 640, 360
        project.settings.fps_numerator, project.settings.fps_denominator = 30, 1
        engine = TimelineEngine(project.timeline)
        title = engine.insert_title("Pop", 0, 2_000_000)
        if effect:
            engine.set_title_animation(title.id, "entry", effect, 16, {})
        factor = 1.06 if effect == "pop" else 1.0
        graph: list[str] = ["color=c=black:s=640x360:r=30:d=2,format=yuv420p[base]"]
        output, _count = append_title_track_layers(
            graph, "base", project, track=None, output_width=640, output_height=360,
            fps="30/1",
            title_inputs={title.id: TitleLayerInput(0, round(400 * factor), round(100 * factor), factor)},
            namespace="t_",
        )
        graph.append(f"[{output}]format=gray[out]")
        return ";".join(graph), project

    def _widths(self, effect: str | None) -> list[int]:
        ffmpeg = _ffmpeg()
        if not ffmpeg:
            self.skipTest("FFmpeg introuvable")
        import cv2

        factor = 1.06 if effect == "pop" else 1.0
        with tempfile.TemporaryDirectory() as folder:
            texture = np.zeros((round(100 * factor), round(400 * factor), 4), np.uint8)
            # Rectangle blanc de 200 px (x facteur de rastérisation) au centre.
            half = round(100 * factor)
            centre = texture.shape[1] // 2
            texture[20:-20, centre - half:centre + half] = 255
            png = Path(folder) / "t.png"
            cv2.imwrite(str(png), texture)
            graph, _project = self._graph(effect)
            script = Path(folder) / "g.txt"
            script.write_text(graph, encoding="utf-8")
            raw = subprocess.run(
                [ffmpeg, "-v", "error", "-i", str(png), filter_complex_file_option(), str(script),
                 "-map", "[out]", "-f", "rawvideo", "-pix_fmt", "gray", "-"],
                capture_output=True, check=True,
            ).stdout
        frames = np.frombuffer(raw, np.uint8).reshape(-1, 360, 640)
        widths = []
        for frame in frames:
            xs = np.nonzero(frame[180] > 128)[0]
            widths.append(int(xs.max() - xs.min() + 1) if len(xs) else 0)
        return widths

    def test_pop_title_returns_to_full_size(self) -> None:
        static = self._widths(None)
        animated = self._widths("pop")
        self.assertGreater(static[40], 190)
        # FFmpeg 8 ramenait chaque image à la taille de la première : ~82 %.
        self.assertAlmostEqual(animated[40], static[40], delta=static[40] * 0.03)
        self.assertAlmostEqual(animated[59], static[59], delta=static[59] * 0.03)

    def test_pop_animation_advances_every_frame(self) -> None:
        animated = self._widths("pop")
        # Image PNG en base de temps 1/25 : sans « settb », deux images de
        # l'animation tombaient au même instant (taille répétée).
        growing = animated[3:8]  # avant : opacité trop faible pour mesurer
        self.assertTrue(all(b > a for a, b in zip(growing, growing[1:])), animated[:10])


if __name__ == "__main__":
    unittest.main()
