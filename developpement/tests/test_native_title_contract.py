from __future__ import annotations

import json
import re
import unittest
from pathlib import Path


ROOT = Path(__file__).resolve().parents[2]  # dossier Cuvio (src, resources)
DEV = ROOT / "developpement"  # V0.4.9.3 : outils de développement regroupés


class NativeTitleContractTests(unittest.TestCase):
    def test_project_schema_contract_is_valid_json(self) -> None:
        payload = json.loads(
            (DEV / "contracts" / "project-v2.schema.json").read_text(encoding="utf-8")
        )
        self.assertEqual(payload["properties"]["schema_version"]["const"], 2)

    def test_header_and_definition_export_the_same_functions(self) -> None:
        header = (DEV / "native" / "text_renderer" / "include" / "cutdeck_text_renderer.h").read_text(encoding="utf-8")
        definition = (DEV / "native" / "text_renderer" / "cutdeck_text_renderer.def").read_text(encoding="utf-8")
        declared = set(re.findall(r"CDTR_CALL\s+(cdtr_[a-z0-9_]+)\s*\(", header))
        exported = {
            line.strip()
            for line in definition.splitlines()
            if line.strip().startswith("cdtr_")
        }
        self.assertEqual(declared, exported)
        self.assertIn("#define CDTR_ABI_VERSION 1u", header)

    def test_reproducible_windows_preset_is_release_x64(self) -> None:
        presets = json.loads((DEV / "CMakePresets.json").read_text(encoding="utf-8"))
        configure = presets["configurePresets"][0]
        self.assertEqual(configure["architecture"], "x64")
        self.assertEqual(configure["cacheVariables"]["CMAKE_CONFIGURATION_TYPES"], "Release")
        cmake = (DEV / "native" / "text_renderer" / "CMakeLists.txt").read_text(encoding="utf-8")
        self.assertIn("/Brepro", cmake)
        self.assertIn("/INCREMENTAL:NO", cmake)

    def test_native_implementation_contains_cpu_warp_and_leak_validation(self) -> None:
        source = (DEV / "native" / "text_renderer" / "src" / "cutdeck_text_renderer.cpp").read_text(encoding="utf-8")
        validation = (DEV / "native" / "text_renderer" / "tests" / "cutdeck_text_renderer_validation.cpp").read_text(encoding="utf-8")
        self.assertIn("CreateWicBitmapRenderTarget", source)
        self.assertIn("D3D_DRIVER_TYPE_WARP", source)
        self.assertIn("DWRITE_FACTORY_TYPE_SHARED", source)
        self.assertGreaterEqual(validation.count("< 1024"), 2)
        self.assertIn("PrivateUsage", validation)

    def test_build_script_runs_native_ctest(self) -> None:
        script = (DEV / "BUILD_NATIVE_TITLES.ps1").read_text(encoding="utf-8")
        self.assertIn("ctest --test-dir", script)

    def test_packaged_windows_dll_matches_abi_1(self) -> None:
        dll = ROOT / "resources" / "native" / "cutdeck_text_renderer.dll"
        payload = dll.read_bytes()
        self.assertGreater(len(payload), 64 * 1024)
        self.assertEqual(payload[:2], b"MZ")
        for exported_name in (
            b"cdtr_get_abi_version",
            b"cdtr_get_build_id",
            b"cdtr_get_capabilities",
            b"cdtr_create_context",
            b"cdtr_destroy_context",
            b"cdtr_context_get_backend",
            b"cdtr_measure_utf8",
            b"cdtr_render_bgra8",
        ):
            self.assertIn(exported_name, payload)
        self.assertIn(b"cutdeck-text-renderer-0.4.7.6.1-abi1-zig-x64", payload)
        self.assertIn(b"DWrite.dll", payload)
        self.assertIn(b"d2d1.dll", payload)
        self.assertIn(b"d3d11.dll", payload)

    def test_v0466_effects_share_the_native_draw_path(self) -> None:
        source = (DEV / "native" / "text_renderer" / "src" / "cutdeck_text_renderer.cpp").read_text(encoding="utf-8")
        self.assertIn("FillRoundedRectangle", source)
        self.assertIn("style.outline_width_px", source)
        self.assertIn("style.shadow_blur_px", source)
        self.assertEqual(source.count("draw_text_layout("), 3)

    def test_v04760_visual_extension_is_append_only_and_legacy_safe(self) -> None:
        header = (DEV / "native" / "text_renderer" / "include" / "cutdeck_text_renderer.h").read_text(encoding="utf-8")
        source = (DEV / "native" / "text_renderer" / "src" / "cutdeck_text_renderer.cpp").read_text(encoding="utf-8")
        legacy = header.index("float line_spacing_multiplier;")
        for field in (
            "letter_spacing_px", "gradient_fill", "secondary_outline",
            "extrusion_depth_px", "glow_radius_px", "decoration_line",
        ):
            self.assertGreater(header.index(field), legacy)
        self.assertIn("kLegacyTextStyleSize", source)
        self.assertIn("request->style->struct_size < kLegacyTextStyleSize", source)
        self.assertIn("cutdeck-text-renderer-0.4.7.6.1-abi1-zig-x64", source)
        self.assertIn("SetCharacterSpacing", source)
        self.assertIn("CreateLinearGradientBrush", source)
        self.assertIn("CDTR_CAP_VISUALS_V3", header)
        self.assertIn("CDTR_CAP_VISUALS_V3", source)

    def test_v04761_bundled_font_extension_is_append_only_and_cached(self) -> None:
        header = (DEV / "native" / "text_renderer" / "include" / "cutdeck_text_renderer.h").read_text(encoding="utf-8")
        source = (DEV / "native" / "text_renderer" / "src" / "cutdeck_text_renderer.cpp").read_text(encoding="utf-8")
        self.assertIn("const char* font_directory_utf8;", header)
        self.assertIn("kLegacyContextOptionsSize", source)
        self.assertIn("CreateFontSetBuilder", source)
        self.assertIn("CreateFontCollectionFromFontSet", source)
        self.assertIn("cached_collection", source)
        self.assertIn("CDTR_CAP_BUNDLED_FONTS", header)
        self.assertIn("CDTR_CAP_BUNDLED_FONTS", source)


if __name__ == "__main__":
    unittest.main()
