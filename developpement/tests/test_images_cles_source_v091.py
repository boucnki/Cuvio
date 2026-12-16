"""V0.9.1 : images-clés attachées à l'image source (rognage réversible)."""

from __future__ import annotations

import unittest

from cuvio.core.keyframes import PropertyKeyframe
from cuvio.core.models import Project, TimelineClip
from cuvio.engines.timeline_engine import TimelineEngine

MEDIA = 10_000_000


def _setup(start: int = 0):
    project = Project()
    engine = TimelineEngine(project.timeline)
    clip = TimelineClip(id="c", media_id="m", timeline_start_us=start, source_in_us=0,
                        source_out_us=4_000_000, track=0)
    clip.property_keyframes["position_x"] = [
        PropertyKeyframe(0, 0.0, "linear"), PropertyKeyframe(4_000_000, 400.0, "linear")]
    project.timeline.clips.append(clip)
    return engine, clip


def _curve(clip):
    return [(k.time_us, round(k.value, 3)) for k in clip.keyframes_for("position_x")]


def _value(clip, relative_us):
    return round(clip.property_value_at("position_x", clip.timeline_start_us + relative_us), 3)


class SourceAnchoredKeyframesTests(unittest.TestCase):
    def test_trim_start_keeps_the_neighbour_and_the_curve_shape(self) -> None:
        engine, clip = _setup()
        engine.trim_start("c", 2_000_000, MEDIA)
        # La voisine hors du clip garde son vrai temps : la courbe est intacte.
        self.assertEqual(_curve(clip), [(-2_000_000, 0.0), (2_000_000, 400.0)])
        self.assertEqual(_value(clip, 0), 200.0)
        self.assertEqual(clip.keyframe_times, [2_000_000])

    def test_trim_start_then_extend_restores_the_animation(self) -> None:
        engine, clip = _setup()
        engine.trim_start("c", 2_000_000, MEDIA)
        engine.trim_start("c", 0, MEDIA)
        # Avant V0.9.1 : [(0, 200), (2 s, 200), (4 s, 400)] — animation perdue.
        self.assertEqual(_curve(clip), [(0, 0.0), (4_000_000, 400.0)])
        self.assertEqual(clip.keyframe_reserve, {})

    def test_trim_end_then_extend_restores_the_animation(self) -> None:
        engine, clip = _setup()
        engine.trim_end("c", 2_000_000, MEDIA)
        self.assertEqual(_value(clip, 2_000_000), 200.0)
        engine.trim_end("c", 4_000_000, MEDIA)
        self.assertEqual(_curve(clip), [(0, 0.0), (4_000_000, 400.0)])

    def test_split_does_not_restart_a_smooth_move(self) -> None:
        engine, clip = _setup()
        for item in clip.property_keyframes["position_x"]:
            item.interpolation = "smooth"
        before = [_value(clip, t) for t in range(0, 4_000_001, 250_000)]
        left, right = engine.split_clip("c", 1_000_000)
        after = [_value(left, t) for t in range(0, 1_000_000, 250_000)] + [
            _value(right, t) for t in range(0, 3_000_001, 250_000)]
        # Avant V0.9.1 : la moitié droite repartait en douceur depuis la coupe.
        self.assertEqual(before, after)

    def test_each_half_of_a_split_keeps_the_whole_curve(self) -> None:
        engine, clip = _setup()
        left, right = engine.split_clip("c", 1_000_000)
        engine.delete_clip(right.id)
        engine.trim_end(left.id, 4_000_000, MEDIA)
        self.assertEqual(_curve(left), [(0, 0.0), (4_000_000, 400.0)])

    def test_speed_keeps_the_animation_on_the_same_source_frames(self) -> None:
        engine, clip = _setup()
        engine.set_clip_speed("c", 200.0)
        self.assertEqual(_curve(clip), [(0, 0.0), (2_000_000, 400.0)])
        engine.set_clip_speed("c", 100.0)
        self.assertEqual(_curve(clip), [(0, 0.0), (4_000_000, 400.0)])

    def test_an_edit_inside_the_trimmed_clip_survives_the_extension(self) -> None:
        engine, clip = _setup()
        engine.trim_start("c", 2_000_000, MEDIA)
        engine.set_property_keyframe("c", "position_x", 1_000_000, -50.0, "linear")
        engine.trim_start("c", 0, MEDIA)
        self.assertEqual(_curve(clip), [(0, 0.0), (3_000_000, -50.0), (4_000_000, 400.0)])

    def test_hidden_keyframes_survive_save_and_load(self) -> None:
        engine, clip = _setup()
        clip.property_keyframes["position_x"] = [
            PropertyKeyframe(0, 0.0, "linear"), PropertyKeyframe(2_000_000, 300.0, "linear"),
            PropertyKeyframe(4_000_000, 400.0, "linear")]
        engine.trim_start("c", 3_000_000, MEDIA)
        restored = TimelineClip.from_dict(clip.to_dict())
        self.assertEqual(_curve(restored), [(-1_000_000, 300.0), (1_000_000, 400.0)])
        self.assertIn((0, 0.0), [(k.time_us, k.value) for k in restored.keyframe_reserve["position_x"]])
        project = Project()
        engine2 = TimelineEngine(project.timeline)
        project.timeline.clips.append(restored)
        engine2.trim_start(restored.id, 0, MEDIA)
        self.assertEqual(_curve(restored), [(0, 0.0), (2_000_000, 300.0), (4_000_000, 400.0)])

    def test_old_projects_without_reserve_load_unchanged(self) -> None:
        engine, clip = _setup()
        data = clip.to_dict()
        self.assertNotIn("keyframe_reserve", data)
        self.assertEqual(_curve(TimelineClip.from_dict(data)), _curve(clip))

    def test_preview_window_does_not_reshape_the_curve(self) -> None:
        from cuvio.services.live_preview_service import LivePreviewService

        engine, clip = _setup()
        for item in clip.property_keyframes["position_x"]:
            item.interpolation = "smooth"
        project = engine.timeline  # noqa: F841 - lisibilité
        full = Project()
        full.timeline.clips.append(clip)
        from cuvio.core.models import MediaAsset

        full.media["m"] = MediaAsset(id="m", source_path="/x.mp4", filename="x.mp4",
                                     duration_us=MEDIA, width=1920, height=1080,
                                     fps_numerator=30, fps_denominator=1, has_audio=False)
        window = LivePreviewService.slice_project(LivePreviewService.__new__(LivePreviewService),
                                                  full, 1_500_000)
        sliced = window.timeline.clips[0]
        for t in range(0, 2_500_001, 250_000):
            self.assertAlmostEqual(
                sliced.property_value_at("position_x", t),
                clip.property_value_at("position_x", 1_500_000 + t), places=6)


if __name__ == "__main__":
    unittest.main()
