from __future__ import annotations

import ctypes
import unittest

from cuvio.core.models import Project, TitleClip, TitleStyle
from cuvio.engines.timeline_engine import TimelineEngine
from cuvio.services.title_texture_cache import (
    RenderedTitleTexture,
    ResilientTitleTextureRenderer,
    _Style,
    _display_text,
    _uses_v04760_visuals,
)


class _Renderer:
    def __init__(self, identity: str) -> None:
        self._identity = identity
        self.calls = 0

    @property
    def identity(self) -> str:
        return self._identity

    def render(self, _title, _settings) -> RenderedTitleTexture:
        self.calls += 1
        return RenderedTitleTexture(1, 1, b"\0\0\0\0", self._identity)


class TitleVisualPropertiesV04760Tests(unittest.TestCase):
    def test_old_style_keeps_neutral_visual_defaults(self) -> None:
        style = TitleStyle.from_dict({
            "font_family": "Segoe UI",
            "font_size_px": 96,
            "font_weight": 400,
            "italic": False,
            "alignment": "center",
            "fill_rgba": [1, 1, 1, 1],
        })
        self.assertEqual(style.letter_spacing_px, 0.0)
        self.assertEqual(style.text_case, "normal")
        self.assertFalse(style.fill_gradient_enabled)
        self.assertEqual(style.secondary_outline_rgba[3], 0.0)
        self.assertEqual(style.extrusion_rgba[3], 0.0)
        self.assertEqual(style.glow_rgba[3], 0.0)
        self.assertFalse(style.decoration_line_enabled)
        self.assertFalse(_uses_v04760_visuals(TitleClip(id="old", style=style)))

    def test_round_trip_preserves_every_new_property(self) -> None:
        style = TitleStyle(
            letter_spacing_px=7.5,
            text_case="uppercase",
            fill_gradient_enabled=True,
            fill_gradient_rgba=(0.2, 0.4, 0.8, 1.0),
            fill_gradient_angle_degrees=33,
            secondary_outline_rgba=(1.0, 0.0, 0.0, 0.8),
            secondary_outline_width_px=9,
            extrusion_rgba=(0.0, 0.0, 0.0, 0.7),
            extrusion_depth_px=14,
            extrusion_angle_degrees=50,
            glow_rgba=(0.1, 0.7, 1.0, 0.6),
            glow_radius_px=18,
            decoration_line_enabled=True,
            decoration_line_position="left",
            decoration_line_rgba=(1.0, 0.8, 0.2, 1.0),
            decoration_line_width_px=5,
            decoration_line_length_percent=70,
            decoration_line_offset_px=10,
        )
        restored = TitleStyle.from_dict(style.to_dict())
        self.assertEqual(restored.to_dict(), style.to_dict())
        self.assertTrue(_uses_v04760_visuals(TitleClip(id="new", style=restored)))

    def test_unicode_case_is_non_destructive(self) -> None:
        title = TitleClip(id="case", text="Été Straße")
        title.style.text_case = "uppercase"
        self.assertEqual(_display_text(title), "ÉTÉ STRASSE")
        self.assertEqual(title.text, "Été Straße")

    def test_engine_accepts_the_complete_visual_style(self) -> None:
        project = Project()
        engine = TimelineEngine(project.timeline)
        title = engine.insert_title("Titre", 0, 2_000_000)
        engine.set_title_properties(title.id, {"style": {
            "letter_spacing_px": 6,
            "text_case": "uppercase",
            "fill_gradient_enabled": True,
            "fill_gradient_rgba": [1, 0, 0, 1],
            "secondary_outline_width_px": 12,
            "extrusion_depth_px": 18,
            "glow_radius_px": 22,
            "decoration_line_enabled": True,
            "decoration_line_position": "top",
        }})
        restored = project.timeline.title_clips[0].style
        self.assertEqual(restored.letter_spacing_px, 6)
        self.assertEqual(restored.text_case, "uppercase")
        self.assertTrue(restored.fill_gradient_enabled)
        self.assertTrue(restored.decoration_line_enabled)
        self.assertIn("native_title_visuals_v3", project.to_dict()["required_features"])

    def test_ctypes_contract_keeps_legacy_prefix_and_appends_visuals(self) -> None:
        self.assertLess(_Style.line_spacing_multiplier.offset, _Style.letter_spacing_px.offset)
        legacy_size = _Style.line_spacing_multiplier.offset + ctypes.sizeof(ctypes.c_float)
        self.assertEqual(_Style.letter_spacing_px.offset, legacy_size)
        self.assertGreater(ctypes.sizeof(_Style), legacy_size)

    def test_old_dll_falls_back_only_for_new_visuals(self) -> None:
        primary = _Renderer("cutdeck-text-renderer-0.4.7.3.2-abi1-zig-x64")
        fallback = _Renderer("qt")
        renderer = ResilientTitleTextureRenderer(primary, fallback)
        legacy = TitleClip(id="legacy")
        renderer.render(legacy, Project().settings)
        enhanced = TitleClip(id="enhanced")
        enhanced.style.glow_rgba = (1, 1, 1, 1)
        enhanced.style.glow_radius_px = 12
        renderer.render(enhanced, Project().settings)
        renderer.render(legacy, Project().settings)
        self.assertEqual(primary.calls, 2)
        self.assertEqual(fallback.calls, 1)


if __name__ == "__main__":
    unittest.main()
