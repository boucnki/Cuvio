from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

from cuvio.core.title_presets import builtin_title_presets
from cuvio.services.title_preset_store import TitlePresetStore


class TitlePresetV04732Tests(unittest.TestCase):
    def test_builtin_catalogue_is_unique_and_normalized(self) -> None:
        presets = builtin_title_presets()
        self.assertGreaterEqual(len(presets), 10)
        self.assertEqual(len({item.id for item in presets}), len(presets))
        self.assertTrue(all(item.builtin for item in presets))
        for preset in presets:
            normalized = preset.normalized_style()
            self.assertIn("font_family", normalized)
            self.assertIn("fill_rgba", normalized)

    def test_user_preset_favorite_recent_and_delete_survive_reload(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "title-presets.json"
            store = TitlePresetStore(path)
            preset = store.save_user(
                "Mon style",
                {"font_family": "Arial", "font_size_px": 123.0},
            )
            self.assertTrue(store.set_favorite(preset.id, True))
            store.mark_recent(preset.id)

            reloaded = TitlePresetStore(path)
            self.assertEqual(reloaded.get(preset.id).name, "Mon style")
            self.assertIn(preset.id, reloaded.favorites)
            self.assertEqual(reloaded.recents[0], preset.id)
            self.assertEqual(
                [item.id for item in reloaded.filtered("mon", "Mes styles")],
                [preset.id],
            )
            self.assertTrue(reloaded.delete_user(preset.id))
            self.assertIsNone(TitlePresetStore(path).get(preset.id))

    def test_applied_style_is_detached_from_catalogue(self) -> None:
        preset = builtin_title_presets()[0]
        first = preset.normalized_style()
        first["font_size_px"] = 999.0
        self.assertNotEqual(preset.normalized_style()["font_size_px"], 999.0)

    def test_corrupt_or_unknown_store_is_ignored(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "title-presets.json"
            path.write_text("{broken", encoding="utf-8")
            self.assertGreaterEqual(len(TitlePresetStore(path).presets), 10)
            path.write_text(json.dumps({"schema_version": 999}), encoding="utf-8")
            self.assertGreaterEqual(len(TitlePresetStore(path).presets), 10)


if __name__ == "__main__":
    unittest.main()
