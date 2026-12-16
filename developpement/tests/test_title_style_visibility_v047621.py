from __future__ import annotations

import unittest

from cuvio.core.models import Project, TitleClip, TitleStyle
from cuvio.core.title_animation import TitleAnimationSlot
from cuvio.core.title_presets import title_preset_by_id


AFFECTED_PRESET_IDS = (
    "builtin-mono-subtle",
    "builtin-documentary",
    "builtin-lower-third",
    "builtin-location-minimal",
    "builtin-date-mono",
    "builtin-chapter-editorial",
)


class TitleStyleVisibilityV047621Tests(unittest.TestCase):
    def test_corrected_styles_keep_visible_ink_around_the_transform_anchor(self) -> None:
        for preset_id in AFFECTED_PRESET_IDS:
            preset = title_preset_by_id(preset_id)
            self.assertIsNotNone(preset, preset_id)
            self.assertEqual(preset.style["alignment"], "center", preset_id)

    def test_applying_corrected_styles_preserves_extreme_user_transform(self) -> None:
        # Values reproduced from the user's diagnostic package.  The former
        # left-aligned texture moved its ink outside the image at this scale.
        title = TitleClip(
            id="diagnostic-title",
            position_x=865.2724594992642,
            position_y=340.3979057591623,
            scale_percent=364.71879303778684,
        )
        title.animation.entry = TitleAnimationSlot(
            effect_id="fade_in", duration_frames=12, enabled=True,
        )
        transform = (title.position_x, title.position_y, title.scale_percent)
        animation = title.animation.to_dict()

        for preset_id in AFFECTED_PRESET_IDS:
            preset = title_preset_by_id(preset_id)
            title.style = TitleStyle.from_dict(preset.normalized_style())
            self.assertEqual(
                (title.position_x, title.position_y, title.scale_percent),
                transform,
                preset_id,
            )
            self.assertEqual(title.animation.to_dict(), animation, preset_id)

    def test_corrected_styles_survive_project_round_trip(self) -> None:
        for preset_id in AFFECTED_PRESET_IDS:
            preset = title_preset_by_id(preset_id)
            title = TitleClip(id=preset_id)
            title.style = TitleStyle.from_dict(preset.normalized_style())
            project = Project()
            project.timeline.title_clips.append(title)
            reopened = Project.from_dict(project.to_dict())
            self.assertEqual(
                reopened.timeline.title_clips[0].style.to_dict(),
                title.style.to_dict(),
                preset_id,
            )


if __name__ == "__main__":
    unittest.main()
