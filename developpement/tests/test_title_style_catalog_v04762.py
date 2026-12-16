from __future__ import annotations

from collections import Counter
import json
import tempfile
import unittest
from pathlib import Path

from cuvio.core.models import Project, TitleClip, TitleStyle
from cuvio.core.title_animation import TitleAnimationSlot
from cuvio.core.title_presets import (
    TITLE_PRESET_CATEGORIES,
    builtin_title_presets,
)
from cuvio.services.bundled_fonts import BUNDLED_FONT_FAMILIES
from cuvio.services.title_preset_store import TitlePresetStore


EXPECTED_NAMES = {
    "Minimal": (
        "Blanc essentiel", "Fin espacé", "Noir moderne", "Mono discret",
    ),
    "Éditorial": (
        "Élégance serif", "Magazine italique", "Documentaire", "Citation fine",
    ),
    "Cinéma": (
        "Générique large", "Or classique", "Noir & blanc", "Festival rouge",
    ),
    "Contour & volume": (
        "Outline blanc", "Outline noir", "Ombre dure", "Néon discret",
    ),
    "Créateur": (
        "Impact jaune", "Pop corail", "Gaming cyan", "Vlog menthe",
    ),
    "Information": (
        "Lower third ligne", "Lieu minimal", "Date mono", "Chapitre éditorial",
    ),
}


class TitleStyleCatalogV04762Tests(unittest.TestCase):
    def test_catalogue_has_exactly_six_families_of_four(self) -> None:
        presets = builtin_title_presets()
        self.assertEqual(TITLE_PRESET_CATEGORIES, tuple(EXPECTED_NAMES))
        self.assertEqual(len(presets), 24)
        self.assertEqual(
            Counter(item.category for item in presets),
            Counter({category: 4 for category in EXPECTED_NAMES}),
        )
        for category, expected_names in EXPECTED_NAMES.items():
            self.assertEqual(
                tuple(item.name for item in presets if item.category == category),
                expected_names,
            )

    def test_every_style_uses_the_portable_font_pack_and_is_distinct(self) -> None:
        presets = builtin_title_presets()
        bundled = set(BUNDLED_FONT_FAMILIES)
        self.assertTrue(all(item.style["font_family"] in bundled for item in presets))
        fingerprints = {
            json.dumps(item.normalized_style(), sort_keys=True)
            for item in presets
        }
        self.assertEqual(len(fingerprints), 24)
        # The catalogue deliberately relies on typography and graphic effects,
        # not on twenty-four interchangeable background cards.
        self.assertTrue(all(item.style["background_rgba"][3] == 0.0 for item in presets))

    def test_catalogue_covers_the_visual_primitives_without_animation_data(self) -> None:
        styles = [TitleStyle.from_dict(item.style) for item in builtin_title_presets()]
        self.assertTrue(any(style.outline_width_px > 0 for style in styles))
        self.assertTrue(any(style.secondary_outline_width_px > 0 for style in styles))
        self.assertTrue(any(style.shadow_rgba[3] > 0 for style in styles))
        self.assertTrue(any(style.fill_gradient_enabled for style in styles))
        self.assertTrue(any(style.extrusion_depth_px > 0 for style in styles))
        self.assertTrue(any(style.glow_radius_px > 0 for style in styles))
        self.assertTrue(any(style.decoration_line_enabled for style in styles))
        self.assertTrue(all("animation" not in item.style for item in builtin_title_presets()))

    def test_applying_a_style_does_not_modify_title_animations(self) -> None:
        title = TitleClip(id="animated")
        title.animation.entry = TitleAnimationSlot(
            effect_id="slide_in", duration_frames=12, enabled=True,
            parameters={"direction": "right"},
        )
        title.animation.accent = TitleAnimationSlot(
            effect_id="pulse", duration_frames=18, enabled=True,
            parameters={"strength": 0.04},
        )
        before = title.animation.to_dict()
        title.style = TitleStyle.from_dict(builtin_title_presets()[19].normalized_style())
        self.assertEqual(title.animation.to_dict(), before)

    def test_all_styles_round_trip_through_the_project_contract(self) -> None:
        for index, preset in enumerate(builtin_title_presets()):
            project = Project()
            title = TitleClip(id=f"style-{index}")
            title.style = TitleStyle.from_dict(preset.normalized_style())
            project.timeline.title_clips.append(title)
            payload = project.to_dict()
            self.assertIn("bundled_title_fonts_v1", payload["required_features"])
            reopened = Project.from_dict(payload)
            self.assertEqual(
                reopened.timeline.title_clips[0].style.to_dict(),
                title.style.to_dict(),
                preset.name,
            )

    def test_old_builtin_favorites_and_recents_migrate_to_the_new_catalogue(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "title-presets-v1.json"
            path.write_text(json.dumps({
                "schema_version": 1,
                "user_presets": [],
                "favorites": ["builtin-soft-shadow", "builtin-glacier"],
                "recents": ["builtin-impact-orange", "builtin-dark-card"],
            }), encoding="utf-8")
            store = TitlePresetStore(path)
            self.assertEqual(
                store.favorites,
                frozenset({"builtin-clean-white", "builtin-gaming-cyan"}),
            )
            self.assertEqual(store.recents, (
                "builtin-social-yellow", "builtin-clean-black",
            ))

    def test_unfiltered_store_keeps_the_curated_family_order(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            store = TitlePresetStore(Path(directory) / "presets.json")
            categories = list(dict.fromkeys(item.category for item in store.filtered()))
            self.assertEqual(categories, list(TITLE_PRESET_CATEGORIES))


if __name__ == "__main__":
    unittest.main()
