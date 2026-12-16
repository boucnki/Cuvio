from __future__ import annotations

import unittest

from cuvio.core.audio_output_policy import audio_output_candidate_specs
from cuvio.core.models import Project
from cuvio.core.title_presets import builtin_title_presets
from cuvio.engines.timeline_engine import TimelineEngine


class ReleaseV0475Tests(unittest.TestCase):
    def test_extended_title_catalogue_is_complete_and_unique(self) -> None:
        presets = builtin_title_presets()
        self.assertEqual(len(presets), 24)
        self.assertEqual(len(presets), len({preset.id for preset in presets}))
        categories = {preset.category for preset in presets}
        self.assertEqual(categories, {
            "Minimal", "Éditorial", "Cinéma", "Contour & volume",
            "Créateur", "Information",
        })

    def test_title_move_preserves_content_style_and_animations(self) -> None:
        project = Project()
        engine = TimelineEngine(project.timeline)
        title = engine.insert_title("Titre mobile", 0, 2_000_000)
        before = title.to_dict()
        moved = engine.move_title(title.id, 3_000_000, title.track)
        self.assertEqual(moved.timeline_start_us, 3_000_000)
        self.assertEqual(moved.text, before["text"])
        self.assertEqual(moved.style.to_dict(), before["style"])
        self.assertEqual(moved.animation.to_dict(), before["animation"])

    def test_stereo_formats_precede_native_multichannel_fallback(self) -> None:
        specs = audio_output_candidate_specs(48_000, 96_000, 8, "f32")
        self.assertEqual(specs[0], (48_000, 2, "s16"))
        first_multichannel = next(i for i, spec in enumerate(specs) if spec[1] == 8)
        self.assertTrue(all(spec[1] in (1, 2) for spec in specs[:first_multichannel]))
        self.assertIn((96_000, 8, "f32"), specs[first_multichannel:])


if __name__ == "__main__":
    unittest.main()
