"""V0.10.9 : fond vert, transparence gardée, masques déplaçables."""

from __future__ import annotations

import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

import numpy as np

from cuvio.core.clip_effects import ClipEffect
from cuvio.core.models import MediaAsset, TimelineClip
from cuvio.core.models.media import decoder_arguments
from cuvio.engines.clip_effect_filters import apply_clip_effects
from cuvio.engines.layer_filters import (
    apply_effects_keeping_alpha,
    chroma_key_filters,
)

S = 1_000_000
W, H = 320, 180


def _ffmpeg() -> str | None:
    try:
        from cuvio.infrastructure.ffmpeg_tools import FFmpegTools

        return FFmpegTools.locate().ffmpeg
    except Exception:  # noqa: BLE001
        return shutil.which("ffmpeg")


def _clip(**extra) -> TimelineClip:
    clip = TimelineClip(id="c", media_id="m", timeline_start_us=0, source_in_us=0,
                        source_out_us=S)
    for key, value in extra.items():
        setattr(clip, key, value)
    return clip


def _green_screen() -> tuple[np.ndarray, np.ndarray]:
    yy, xx = np.mgrid[0:H, 0:W].astype(np.float32)
    light = 0.85 + 0.2 * np.exp(-((xx - 80) ** 2 + (yy - 60) ** 2) / (2 * 120 ** 2))
    img = np.zeros((H, W, 3), np.float32)
    img[..., 0], img[..., 1], img[..., 2] = 40 * light, 170 * light, 70 * light
    inside = ((xx - W / 2) ** 2 / 60 ** 2 + (yy - H / 2) ** 2 / 75 ** 2) < 1
    img[inside] = (200, 150, 120)
    return np.clip(img, 0, 255).astype(np.uint8), inside


class ModelTests(unittest.TestCase):
    def test_round_trip_only_when_enabled(self) -> None:
        self.assertNotIn("chroma_enabled", _clip().to_dict())
        clip = _clip(chroma_enabled=True, chroma_color="#22AA44", chroma_tolerance=150)
        clip.clamp_layer()
        copy = TimelineClip.from_dict(clip.to_dict())
        self.assertTrue(copy.chroma_enabled)
        self.assertEqual(copy.chroma_color, "#22aa44")
        self.assertEqual(copy.chroma_tolerance, 100.0)

    def test_split_keeps_key(self) -> None:
        other = _clip()
        other.copy_layer_style_from(_clip(chroma_enabled=True, chroma_color="#112233"))
        self.assertTrue(other.chroma_enabled)
        self.assertEqual(other.chroma_color, "#112233")

    def test_decoder_and_proxy_for_alpha_media(self) -> None:
        from cuvio.services.preview_proxy_service import PreviewProxyService

        webm = MediaAsset(id="m", source_path=__file__, filename="a.webm", duration_us=S,
                          width=3840, height=2160, fps_numerator=30, video_codec="vp9",
                          has_alpha=True)
        self.assertEqual(decoder_arguments(webm), ["-c:v", "libvpx-vp9"])
        self.assertFalse(PreviewProxyService(cache_root=tempfile.mkdtemp()).needs_proxy(webm))
        webm.has_alpha = False
        self.assertEqual(decoder_arguments(webm), [])

    def test_auto_key_color(self) -> None:
        from cuvio.services.chroma_sample import auto_key_color, sample_color

        frame, _inside = _green_screen()
        colour = auto_key_color(frame)
        r, g, b = (int(colour[i:i + 2], 16) for i in (1, 3, 5))
        self.assertGreater(g, r + 80)
        self.assertGreater(g, b + 60)
        self.assertEqual(sample_color(frame, 0.5, 0.5), "#c89678")
        self.assertIsNone(auto_key_color(np.full((50, 50, 3), 120, np.uint8)))


@unittest.skipUnless(_ffmpeg(), "FFmpeg absent")
class RenderTests(unittest.TestCase):
    def _render(self, clip: TimelineClip, image: np.ndarray, *, effects: bool) -> np.ndarray:
        work = Path(tempfile.mkdtemp())
        image.tofile(work / "in.raw")
        graph: list[str] = []
        chain = ["[0:v]format=rgba", *chroma_key_filters(clip)]
        if effects:
            media = MediaAsset(id="m", source_path="x", filename="x", duration_us=S,
                               width=W, height=H, fps_numerator=25)
            chain = apply_effects_keeping_alpha(
                graph, chain, clip, media, apply_effects=apply_clip_effects,
                namespace="t", out_width=W, out_height=H, fps=25.0,
            )
        graph.append(",".join(chain) + ",format=rgba[vout]")
        result = subprocess.run(
            [_ffmpeg(), "-v", "error", "-f", "rawvideo", "-pix_fmt", "rgb24",
             "-s", f"{W}x{H}", "-r", "25", "-stream_loop", "2", "-i", str(work / "in.raw"),
             "-filter_complex", ";".join(graph), "-map", "[vout]", "-frames:v", "2",
             "-f", "rawvideo", "-pix_fmt", "rgba", "-"],
            capture_output=True, check=False,
        )
        self.assertEqual(result.returncode, 0, result.stderr.decode()[-800:])
        return np.frombuffer(result.stdout, np.uint8).reshape(-1, H, W, 4)[-1].astype(float)

    def _key(self) -> tuple[TimelineClip, np.ndarray, np.ndarray]:
        from cuvio.services.chroma_sample import auto_key_color

        image, inside = _green_screen()
        clip = _clip(chroma_enabled=True, chroma_color=auto_key_color(image))
        return clip, image, inside

    def test_default_settings_remove_background_keep_subject(self) -> None:
        clip, image, inside = self._key()
        alpha = self._render(clip, image, effects=False)[..., 3] / 255
        edge = np.zeros_like(inside)
        edge[3:-3, 3:-3] = inside[3:-3, 3:-3]
        core = edge & np.roll(inside, 4, 0) & np.roll(inside, -4, 0) \
            & np.roll(inside, 4, 1) & np.roll(inside, -4, 1)
        far = ~(np.roll(inside, 4, 0) | np.roll(inside, -4, 0)
                | np.roll(inside, 4, 1) | np.roll(inside, -4, 1) | inside)
        self.assertLess(float(alpha[far].mean()), 0.01)      # fond retiré
        self.assertGreater(float(alpha[core].mean()), 0.99)  # sujet gardé

    def test_spill_removes_green_cast(self) -> None:
        clip, image, inside = self._key()
        spilled = image.copy()
        spilled[inside] = (180, 175, 120)  # sujet teinté de vert
        clip.chroma_spill = 0.0
        plain = self._render(clip, spilled, effects=False)
        clip.chroma_spill = 100.0
        fixed = self._render(clip, spilled, effects=False)
        g_plain = plain[inside][:, 1].mean() - plain[inside][:, 0].mean()
        g_fixed = fixed[inside][:, 1].mean() - fixed[inside][:, 0].mean()
        self.assertLess(g_fixed, g_plain - 5)

    def test_transparency_survives_effects(self) -> None:
        clip, image, inside = self._key()
        for kind in ("vignette", "noir_blanc", "zoom_point"):
            effect = ClipEffect.create(kind)
            effect.amount = 60.0
            clip.effects.append(effect)
        alpha = self._render(clip, image, effects=True)[..., 3] / 255
        self.assertLess(float(alpha[5:20, 5:40].mean()), 0.02)
        self.assertGreater(float(alpha[H // 2 - 5:H // 2 + 5, W // 2 - 5:W // 2 + 5].mean()), 0.98)


@unittest.skipUnless(_ffmpeg(), "FFmpeg absent")
class ProbeAlphaTests(unittest.TestCase):
    def test_transparent_files_are_detected(self) -> None:
        from cuvio.infrastructure.ffprobe_service import FFprobeService

        work = Path(tempfile.mkdtemp())
        source = ("color=c=0xff8800:s=64x36:r=10:d=0.3,format=rgba,"
                  "geq=r='r(X,Y)':g='g(X,Y)':b='b(X,Y)':a='255*lt(X,32)'")
        jobs = {
            "a.webm": ["-c:v", "libvpx-vp9", "-pix_fmt", "yuva420p"],
            "a.mov": ["-c:v", "prores_ks", "-profile:v", "4444", "-pix_fmt", "yuva444p10le"],
            "a.png": ["-frames:v", "1"],
            "b.mp4": ["-c:v", "libx264", "-pix_fmt", "yuv420p"],
        }
        for name, options in jobs.items():
            subprocess.run([_ffmpeg(), "-v", "error", "-y", "-f", "lavfi", "-i", source,
                            *options, str(work / name)], check=True)
        probe = FFprobeService()
        self.assertTrue(probe.probe(work / "a.webm").has_alpha)
        self.assertTrue(probe.probe(work / "a.mov").has_alpha)
        self.assertTrue(probe.probe(work / "a.png").has_alpha)
        self.assertFalse(probe.probe(work / "b.mp4").has_alpha)


if __name__ == "__main__":
    unittest.main()
