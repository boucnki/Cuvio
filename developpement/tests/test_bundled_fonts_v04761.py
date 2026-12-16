from __future__ import annotations

import ctypes
import hashlib
import unittest

from cuvio.core.models import Project, TitleClip
from cuvio.services.bundled_fonts import (
    BUNDLED_FONT_BUNDLE_ID,
    BUNDLED_FONT_FAMILIES,
    BUNDLED_FONTS,
    bundled_font_directory,
    bundled_fonts_complete,
    is_bundled_font,
)
from cuvio.services.title_texture_cache import (
    RenderedTitleTexture,
    ResilientTitleTextureRenderer,
    _ContextOptions,
)


EXPECTED_HASHES = {
    "ArchivoBlack-Regular.ttf": "dd9a89a019b4849f66ab75455fe7bdf931311042cbb0f0f97acc061539703180",
    "Inter-Italic-Variable.ttf": "acd98e64795781b2058f07b18475e0ecee2a0fe2b42a49e2f9e37d0d6bf66ce6",
    "Inter-Variable.ttf": "29160a80ff49ddcab2c97711247e08b1fab27a484a329ce8b813d820dc559031",
    "JetBrainsMono-Italic-Variable.ttf": "85ae2a5cd3f56baf1ce1c21a851322c58e3d8fbe8e8ad4a4d090a820dd7fe558",
    "JetBrainsMono-Variable.ttf": "48715a42ec242c21e9f02692891e147d022299a52e48d5e413e1a942193ffeda",
    "Lora-Italic-Variable.ttf": "22d8d8854b53807aa664ca34f2031a9ed57a1d0dea296b8b96cdd3aad937a2b3",
    "Lora-Variable.ttf": "822a6621ccbe8d97d20ac88c1c41f5615c9c2c202eaa75f272cd452aac6475a7",
    "Manrope-Variable.ttf": "3ae11c49db0455a3cc33e37d380f20fdb8c7f8b41dc07625c177e3d87a9d6ae6",
    "Oswald-Variable.ttf": "5b38c246e255a12f5712d640d56bcced0472466fc68983d2d0410ec0457c2817",
    "PlayfairDisplay-Italic-Variable.ttf": "a5e26dc5e2e77fb2803a0bf02fd4f81ee136ec8dea863ccdb0c59a263b21378b",
    "PlayfairDisplay-Variable.ttf": "c40f2293766a503bc70cce9e512ef844a4ccb7cbcde792fe2ea31d191917d8d6",
    "SpaceGrotesk-Variable.ttf": "acad6de1fc93436f5c0f1f4137751ef04f1aea3063e7036535970ffcfbd79f72",
}


class _Renderer:
    def __init__(self, identity: str, bundled: bool = False) -> None:
        self._identity = identity
        self.supports_bundled_fonts = bundled
        self.calls = 0

    @property
    def identity(self) -> str:
        return self._identity

    def render(self, _title, _settings) -> RenderedTitleTexture:
        self.calls += 1
        return RenderedTitleTexture(1, 1, b"\0\0\0\0", self._identity)


class BundledFontsV04761Tests(unittest.TestCase):
    def test_catalogue_contains_the_eight_roadmap_families(self) -> None:
        self.assertEqual(BUNDLED_FONT_BUNDLE_ID, "gf-ofl-2026-10-05-v2")
        # The eight title families stay first; V0.4.8.3 appends the fonts of
        # the subtitle styles.
        self.assertEqual(BUNDLED_FONT_FAMILIES[:8], (
            "Inter", "Manrope", "Oswald", "Playfair Display", "Lora",
            "Space Grotesk", "Archivo Black", "JetBrains Mono",
        ))
        self.assertTrue(all(is_bundled_font(name) for name in BUNDLED_FONT_FAMILIES))
        self.assertFalse(is_bundled_font("Segoe UI"))

    def test_font_files_and_ofl_licenses_are_complete_and_immutable(self) -> None:
        root = bundled_font_directory()
        self.assertTrue(bundled_fonts_complete())
        for filename, expected in EXPECTED_HASHES.items():
            self.assertEqual(hashlib.sha256((root / filename).read_bytes()).hexdigest(), expected)
        for font in BUNDLED_FONTS:
            license_text = (root / "licenses" / font.license_file).read_text(
                encoding="utf-8"
            )
            self.assertTrue(
                "SIL OPEN FONT LICENSE" in license_text.upper()
                or "APACHE LICENSE" in license_text.upper()
            )

    def test_native_context_extension_preserves_the_abi1_prefix(self) -> None:
        self.assertEqual(_ContextOptions.font_directory_utf8.offset, 16)
        self.assertEqual(
            ctypes.sizeof(_ContextOptions),
            16 + ctypes.sizeof(ctypes.c_void_p),
        )

    def test_old_native_dll_falls_back_only_for_bundled_titles(self) -> None:
        primary = _Renderer("old-native", bundled=False)
        fallback = _Renderer("qt")
        renderer = ResilientTitleTextureRenderer(primary, fallback)
        classic = TitleClip(id="classic")
        bundled = TitleClip(id="bundled")
        bundled.style.font_family = "Inter"
        renderer.render(classic, Project().settings)
        renderer.render(bundled, Project().settings)
        renderer.render(classic, Project().settings)
        self.assertEqual(primary.calls, 2)
        self.assertEqual(fallback.calls, 1)

    def test_project_negotiates_the_bundled_font_feature_only_when_needed(self) -> None:
        classic = Project()
        classic.timeline.title_clips.append(TitleClip(id="classic"))
        self.assertNotIn("bundled_title_fonts_v1", classic.to_dict()["required_features"])
        bundled = Project()
        title = TitleClip(id="bundled")
        title.style.font_family = "Space Grotesk"
        bundled.timeline.title_clips.append(title)
        self.assertIn("bundled_title_fonts_v1", bundled.to_dict()["required_features"])


if __name__ == "__main__":
    unittest.main()
