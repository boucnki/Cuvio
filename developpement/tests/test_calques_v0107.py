"""V0.10.7 : calques (modes de fusion, bordure, coins, incrustation)."""

from __future__ import annotations

import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

import numpy as np

from cuvio.core.clip_effects import ClipEffect
from cuvio.core.layers import (
    BLEND_MODES,
    LAYER_PRESETS,
    blend_mode,
    layer_preset,
    preset_placement,
)
from cuvio.core.models import TimelineClip
from cuvio.core.models.timeline import Timeline
from cuvio.engines.layer_filters import (
    TrackLayers,
    apply_clip_frame_style,
    scaled_frame_size,
)
from cuvio.engines.timeline_engine import TimelineEngine

S = 1_000_000


def _ffmpeg() -> str | None:
    try:
        from cuvio.infrastructure.ffmpeg_tools import FFmpegTools

        return FFmpegTools.locate().ffmpeg
    except Exception:  # noqa: BLE001
        return shutil.which("ffmpeg")


def _clip(**extra) -> TimelineClip:
    clip = TimelineClip(id="c", media_id="m", timeline_start_us=0, source_in_us=0,
                        source_out_us=4 * S)
    for key, value in extra.items():
        setattr(clip, key, value)
    return clip


class ModelTests(unittest.TestCase):
    def test_round_trip_and_defaults(self) -> None:
        self.assertNotIn("blend_mode", _clip().to_dict())
        self.assertNotIn("border_percent", _clip().to_dict())
        clip = _clip(blend_mode="screen", border_percent=2.5, border_color="#FF8800",
                     corner_radius_percent=30.0)
        clip.clamp_layer()
        copy = TimelineClip.from_dict(clip.to_dict())
        self.assertEqual(copy.blend_mode, "screen")
        self.assertEqual(copy.border_percent, 2.5)
        self.assertEqual(copy.border_color, "#ff8800")
        self.assertEqual(copy.corner_radius_percent, 30.0)

    def test_invalid_values_are_clamped(self) -> None:
        data = _clip().to_dict()
        data.update(blend_mode="inconnu", border_percent=99, border_color="rouge",
                    corner_radius_percent=-4)
        clip = TimelineClip.from_dict(data)
        self.assertEqual(clip.blend_mode, "normal")
        self.assertEqual(clip.border_percent, 20.0)
        self.assertEqual(clip.border_color, "#ffffff")
        self.assertEqual(clip.corner_radius_percent, 0.0)

    def test_split_keeps_effects_and_layer(self) -> None:
        timeline = Timeline()
        clip = _clip(blend_mode="multiply", corner_radius_percent=20.0)
        clip.effects.append(ClipEffect.create("vignette"))
        timeline.clips.append(clip)
        left, right = TimelineEngine(timeline).split_clip("c", 2 * S)
        for item in (left, right):
            self.assertEqual(len(item.effects), 1)
            self.assertEqual(item.blend_mode, "multiply")
            self.assertEqual(item.corner_radius_percent, 20.0)
        self.assertIsNot(left.effects[0], right.effects[0])


class PresetTests(unittest.TestCase):
    def test_pip_corner_stays_inside_with_margin(self) -> None:
        p = preset_placement(layer_preset("pip_bas_droite"), 1920, 1080, 1920, 1080)
        self.assertAlmostEqual(p.scale_percent, 34.0, places=3)
        w, h = 1920 * 0.34, 1080 * 0.34
        right = 960 + p.position_x + w / 2
        bottom = 540 + p.position_y + h / 2
        self.assertAlmostEqual(1920 - right, 0.04 * 1080, places=2)
        self.assertAlmostEqual(1080 - bottom, 0.04 * 1080, places=2)

    def test_half_screen_fills_its_half(self) -> None:
        p = preset_placement(layer_preset("moitie_gauche"), 1920, 1080, 1920, 1080)
        self.assertAlmostEqual(p.crop_left_percent, 25.0, places=3)
        self.assertAlmostEqual(p.crop_right_percent, 25.0, places=3)
        self.assertAlmostEqual(p.position_x, -480.0, places=2)
        # Image recadrée 960x1080, ajustée dans 1920x1080 : 960 de large ;
        # la moitié gauche fait 960 : échelle 100 %.
        self.assertAlmostEqual(p.scale_percent, 100.0, places=2)

    def test_vertical_source_in_top_half(self) -> None:
        p = preset_placement(layer_preset("moitie_haut"), 1080, 1920, 1920, 1080)
        self.assertGreater(p.crop_top_percent, 0.0)
        cw = 1080
        ch = 1920 * (1 - (p.crop_top_percent + p.crop_bottom_percent) / 100)
        self.assertAlmostEqual(cw / ch, 1920 / 540, places=3)

    def test_all_presets_have_labels(self) -> None:
        for preset in LAYER_PRESETS:
            self.assertTrue(preset.label)

    def test_scaled_size_matches_ffmpeg_rounding(self) -> None:
        self.assertEqual(scaled_frame_size(1920, 1080, 0.34), (652, 366))
        self.assertEqual(scaled_frame_size(480, 270, 1.0), (480, 270))


def _reference(mode: str, b: np.ndarray, s: np.ndarray) -> np.ndarray:
    if mode == "multiply":
        return b * s
    if mode == "screen":
        return b + s - b * s
    if mode == "overlay":
        return np.where(b <= 0.5, 2 * b * s, 1 - 2 * (1 - b) * (1 - s))
    if mode == "hardlight":
        return np.where(s <= 0.5, 2 * b * s, 1 - 2 * (1 - b) * (1 - s))
    if mode == "softlight":  # variante Pegtop
        return (1 - 2 * s) * b * b + 2 * s * b
    if mode == "darken":
        return np.minimum(b, s)
    if mode == "lighten":
        return np.maximum(b, s)
    if mode == "add":
        return np.minimum(1, b + s)
    if mode == "color_dodge":
        return np.where(b <= 0, 0, np.where(s >= 1, 1, np.minimum(1, b / np.maximum(1e-9, 1 - s))))
    if mode == "color_burn":
        return np.where(b >= 1, 1, np.where(s <= 0, 0, 1 - np.minimum(1, (1 - b) / np.maximum(s, 1e-9))))
    if mode == "difference":
        return np.abs(b - s)
    if mode == "exclusion":
        return b + s - 2 * b * s
    if mode == "subtract":
        return np.maximum(0, b - s)
    return s


@unittest.skipUnless(_ffmpeg(), "FFmpeg absent")
class BlendRenderTests(unittest.TestCase):
    """Le graphe produit par ``TrackLayers`` donne bien chaque mode, dosé par
    la transparence du clip, et rien en dehors du clip."""

    N = 32

    def _render(self, mode: str, alpha: int) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
        n = self.N
        v = np.linspace(0, 255, n).round().astype(np.uint8)
        base = np.repeat(np.repeat(v[None, :], n, 0)[..., None], 3, 2)
        layer = np.zeros((n, n, 4), np.uint8)
        layer[..., :3] = np.repeat(np.repeat(v[:, None], n, 1)[..., None], 3, 2)
        layer[..., 3] = alpha
        work = Path(tempfile.mkdtemp())
        # 3 images de fond, le clip couvre l'image 1 seulement.
        np.concatenate([base] * 3).tofile(work / "b.raw")
        layer.tofile(work / "l.raw")
        filters = [f"[1:v]format=rgba,setsar=1[seg0]", "[0:v]format=rgba,setsar=1[base]"]
        layers = TrackLayers(width=n, height=n, fps="25", prefix="t")
        layers.add(filters, "seg0", mode, 1, 2)
        out = layers.compose(filters, "base", 1)
        filters.append(f"[{out}]format=rgb24[vout]")
        result = subprocess.run(
            [_ffmpeg(), "-v", "error",
             "-f", "rawvideo", "-pix_fmt", "rgb24", "-s", f"{n}x{n}", "-r", "25",
             "-i", str(work / "b.raw"),
             "-f", "rawvideo", "-pix_fmt", "rgba", "-s", f"{n}x{n}", "-r", "25",
             "-i", str(work / "l.raw"),
             "-filter_complex", ";".join(filters), "-map", "[vout]",
             "-frames:v", "3", "-f", "rawvideo", "-pix_fmt", "rgb24", "-"],
            capture_output=True, check=False,
        )
        self.assertEqual(result.returncode, 0, result.stderr.decode()[-800:])
        frames = np.frombuffer(result.stdout, np.uint8).reshape(3, n, n, 3)
        return frames.astype(np.float64) / 255, base / 255.0, layer[..., :3] / 255.0

    def test_every_mode_matches_reference(self) -> None:
        for mode in BLEND_MODES:
            if mode.key == "normal":
                continue
            with self.subTest(mode=mode.key):
                frames, b, s = self._render(mode.key, 255)
                expected = _reference(mode.key, b, s)
                error = np.abs(frames[1] - expected) * 255
                # Densité ± : bords d'une division (s = 1, b = 0) exclus.
                inner = error[2:-2, 2:-2] if mode.key.startswith("color_") else error
                limit = 3.5 if mode.key == "softlight" else 2.5
                self.assertLess(float(np.percentile(inner, 99)), limit)
                # Avant et après le clip : le fond, intact.
                for index in (0, 2):
                    self.assertLess(float(np.abs(frames[index] - b).max() * 255), 1.01)

    def test_clip_transparency_doses_the_mode(self) -> None:
        for key in ("multiply", "color_dodge"):
            with self.subTest(mode=key):
                frames, b, s = self._render(key, 128)
                a = 128 / 255
                expected = b * (1 - a) + _reference(key, b, s) * a
                error = np.abs(frames[1] - expected)[2:-2, 2:-2] * 255
                self.assertLess(float(np.percentile(error, 99)), 3.0)


@unittest.skipUnless(_ffmpeg(), "FFmpeg absent")
class FrameStyleTests(unittest.TestCase):
    def test_round_corners_and_border(self) -> None:
        w, h = 200, 100
        clip = _clip(corner_radius_percent=60.0, border_percent=10.0, border_color="#00ff00")
        graph: list[str] = []
        chain = apply_clip_frame_style(
            graph, ["[0:v]format=rgba"], clip, width=w, height=h, namespace="s", fps=25,
        )
        graph.append(",".join(chain) + ",format=rgba[vout]")
        result = subprocess.run(
            [_ffmpeg(), "-v", "error", "-f", "lavfi", "-i",
             f"color=c=red:s={w}x{h}:r=25:d=0.2",
             "-filter_complex", ";".join(graph), "-map", "[vout]",
             "-frames:v", "2", "-f", "rawvideo", "-pix_fmt", "rgba", "-"],
            capture_output=True, check=False,
        )
        self.assertEqual(result.returncode, 0, result.stderr.decode()[-800:])
        frames = np.frombuffer(result.stdout, np.uint8).reshape(-1, h, w, 4)
        self.assertEqual(len(frames), 2)  # le masque répété ne rallonge pas le clip
        img = frames[1].astype(int)
        self.assertEqual(img[0, 0, 3], 0)  # coin arrondi : transparent
        self.assertEqual(img[h - 1, w - 1, 3], 0)
        np.testing.assert_allclose(img[h // 2, w // 2], [255, 0, 0, 255], atol=2)
        # Bordure de 10 px (10 % de 100) : verte au bord gauche, au milieu.
        np.testing.assert_allclose(img[h // 2, 4], [0, 255, 0, 255], atol=3)
        np.testing.assert_allclose(img[h // 2, 14], [255, 0, 0, 255], atol=3)

    def test_no_style_leaves_chain_untouched(self) -> None:
        chain = ["[0:v]null"]
        self.assertIs(
            apply_clip_frame_style([], chain, _clip(), width=10, height=10, namespace="x", fps=25),
            chain,
        )


class BlendCatalogueTests(unittest.TestCase):
    def test_unknown_key_falls_back_to_normal(self) -> None:
        self.assertEqual(blend_mode("???").key, "normal")
        self.assertEqual(len({m.key for m in BLEND_MODES}), len(BLEND_MODES))


if __name__ == "__main__":
    unittest.main()
