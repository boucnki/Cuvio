"""Core editing operations of TimelineEngine (V0.4.7.4).

These mutations are where a regression destroys a user's edit, yet they had no
automated coverage before this version.
"""
from __future__ import annotations

import unittest

from cuvio.core.exceptions import TimelineError
from cuvio.core.models import Project
from cuvio.core.models.media import MediaAsset
from cuvio.engines.timeline_engine import TimelineEngine

SECOND = 1_000_000


def video(media_id: str = "v1", duration_us: int = 10 * SECOND) -> MediaAsset:
    return MediaAsset(
        id=media_id, source_path=f"/media/{media_id}.mp4", filename=f"{media_id}.mp4",
        duration_us=duration_us, width=1920, height=1080, fps_numerator=30,
        has_audio=True, audio_codec="aac",
    )


def image(media_id: str = "img") -> MediaAsset:
    return MediaAsset(
        id=media_id, source_path=f"/media/{media_id}.jpg", filename=f"{media_id}.jpg",
        duration_us=3600 * SECOND, width=4032, height=3024, fps_numerator=30,
        media_kind="image",
    )


class TimelineEngineTests(unittest.TestCase):
    def setUp(self) -> None:
        self.project = Project()
        self.engine = TimelineEngine(self.project.timeline)
        self.media = video()
        self.project.media[self.media.id] = self.media

    def clips_on(self, track: int = 0):
        return sorted(
            (clip for clip in self.project.timeline.clips if clip.track == track),
            key=lambda clip: clip.timeline_start_us,
        )

    # -- insertion -------------------------------------------------------
    def test_insert_appends_at_track_end(self) -> None:
        first = self.engine.insert_media(self.media)
        second = self.engine.insert_media(self.media)
        self.assertEqual(first.timeline_start_us, 0)
        self.assertEqual(second.timeline_start_us, first.timeline_end_us)
        self.assertEqual(self.project.timeline.duration_us, 20 * SECOND)

    def test_overlapping_insert_is_refused_without_ripple(self) -> None:
        self.engine.insert_media(self.media, 0)
        with self.assertRaises(TimelineError):
            self.engine.insert_media(self.media, 5 * SECOND)
        self.assertEqual(len(self.project.timeline.clips), 1)

    def test_ripple_insert_pushes_following_clips(self) -> None:
        self.engine.insert_media(self.media, 0)
        later = self.engine.insert_media(self.media, 10 * SECOND)
        self.engine.insert_media(
            self.media, 10 * SECOND, ripple_on_collision=True,
            clip_duration_us=2 * SECOND,
        )
        self.assertEqual(later.timeline_start_us, 12 * SECOND)

    def test_image_uses_default_still_duration(self) -> None:
        still = image()
        self.project.media[still.id] = still
        clip = self.engine.insert_media(still)
        self.assertGreater(clip.duration_us, 0)
        self.assertLess(clip.duration_us, still.duration_us)

    def test_too_short_media_is_refused(self) -> None:
        tiny = video("tiny", duration_us=10_000)
        with self.assertRaises(TimelineError):
            self.engine.insert_media(tiny)

    # -- split -----------------------------------------------------------
    def test_split_keeps_source_continuity_and_total_duration(self) -> None:
        clip = self.engine.insert_media(self.media, 2 * SECOND)
        left, right = self.engine.split_clip(clip.id, 6 * SECOND)
        self.assertEqual(left.timeline_end_us, right.timeline_start_us)
        self.assertEqual(left.source_out_us, right.source_in_us)
        self.assertEqual(left.duration_us + right.duration_us, 10 * SECOND)
        self.assertEqual(right.timeline_end_us, 12 * SECOND)
        self.assertNotEqual(left.id, right.id)

    def test_split_too_close_to_edges_is_refused(self) -> None:
        clip = self.engine.insert_media(self.media, 0)
        for position in (1_000, clip.timeline_end_us - 1_000):
            with self.assertRaises(TimelineError):
                self.engine.split_clip(clip.id, position)
        self.assertEqual(len(self.project.timeline.clips), 1)

    # -- delete ----------------------------------------------------------
    def test_ripple_delete_closes_the_gap_on_the_same_track_only(self) -> None:
        a = self.engine.insert_media(self.media, 0)
        b = self.engine.insert_media(self.media)
        c = self.engine.insert_media(self.media)
        other = self.engine.insert_media(self.media, 20 * SECOND, track=1)
        self.engine.delete_clip(b.id, ripple=True)
        self.assertEqual(c.timeline_start_us, a.timeline_end_us)
        self.assertEqual(other.timeline_start_us, 20 * SECOND)

    def test_plain_delete_leaves_a_gap(self) -> None:
        self.engine.insert_media(self.media, 0)
        b = self.engine.insert_media(self.media)
        c = self.engine.insert_media(self.media)
        self.engine.delete_clip(b.id)
        self.assertEqual(c.timeline_start_us, 20 * SECOND)

    def test_delete_unknown_clip_fails_without_side_effect(self) -> None:
        self.engine.insert_media(self.media, 0)
        with self.assertRaises(TimelineError):
            self.engine.delete_clips(["missing"])
        self.assertEqual(len(self.project.timeline.clips), 1)

    # -- move ------------------------------------------------------------
    def test_move_into_collision_rolls_back(self) -> None:
        a = self.engine.insert_media(self.media, 0)
        b = self.engine.insert_media(self.media)
        with self.assertRaises(TimelineError):
            self.engine.move_clip(b.id, 5 * SECOND)
        self.assertEqual(b.timeline_start_us, a.timeline_end_us)

    def test_move_before_zero_is_refused(self) -> None:
        clip = self.engine.insert_media(self.media, SECOND)
        with self.assertRaises(TimelineError):
            self.engine.move_clip(clip.id, -SECOND)
        self.assertEqual(clip.timeline_start_us, SECOND)

    def test_move_to_another_video_track(self) -> None:
        clip = self.engine.insert_media(self.media, 0)
        self.engine.move_clips([clip.id], clip.id, 3 * SECOND, new_anchor_track=1)
        self.assertEqual((clip.track, clip.timeline_start_us), (1, 3 * SECOND))

    def test_nudge_moves_by_delta(self) -> None:
        clip = self.engine.insert_media(self.media, SECOND)
        self.engine.nudge_clips([clip.id], 40_000)
        self.assertEqual(clip.timeline_start_us, SECOND + 40_000)

    # -- trim ------------------------------------------------------------
    def test_trim_start_moves_in_point_and_timeline_start_together(self) -> None:
        clip = self.engine.insert_media(self.media, 0)
        self.engine.trim_start(clip.id, 2 * SECOND, self.media.duration_us)
        self.assertEqual(clip.source_in_us, 2 * SECOND)
        self.assertEqual(clip.timeline_start_us, 2 * SECOND)
        self.assertEqual(clip.timeline_end_us, 10 * SECOND)

    def test_trim_end_is_bounded_by_media_and_neighbour(self) -> None:
        a = self.engine.insert_media(self.media, 0)
        self.engine.trim_end(a.id, 4 * SECOND, self.media.duration_us)
        self.assertEqual(a.duration_us, 4 * SECOND)
        # Extending beyond the media is clamped, not an error.
        self.engine.trim_end(a.id, 99 * SECOND, self.media.duration_us)
        self.assertEqual(a.source_out_us, self.media.duration_us)
        b = self.engine.insert_media(self.media)
        self.engine.trim_end(a.id, 5 * SECOND, self.media.duration_us)
        b.timeline_start_us = 5 * SECOND
        with self.assertRaises(TimelineError):
            self.engine.trim_end(a.id, 8 * SECOND, self.media.duration_us)
        self.assertEqual(a.source_out_us, 5 * SECOND)

    def test_trim_start_past_out_point_is_refused(self) -> None:
        clip = self.engine.insert_media(self.media, 0)
        with self.assertRaises(TimelineError):
            self.engine.trim_start(clip.id, 10 * SECOND, self.media.duration_us)
        self.assertEqual(clip.source_in_us, 0)

    # -- speed and locks ---------------------------------------------------
    def test_speed_change_scales_timeline_duration(self) -> None:
        clip = self.engine.insert_media(self.media, 0)
        self.engine.set_clip_speed(clip.id, 200.0)
        self.assertEqual(clip.duration_us, 5 * SECOND)
        self.engine.set_clip_speed(clip.id, 1_000.0)  # clamped to 400 %
        self.assertAlmostEqual(clip.speed_percent, 400.0)

    def test_locked_track_refuses_every_mutation(self) -> None:
        clip = self.engine.insert_media(self.media, 0)
        self.engine.set_track_state(0, "locked", True)
        for action in (
            lambda: self.engine.split_clip(clip.id, 5 * SECOND),
            lambda: self.engine.delete_clip(clip.id),
            lambda: self.engine.move_clip(clip.id, SECOND),
            lambda: self.engine.trim_end(clip.id, 4 * SECOND, self.media.duration_us),
            lambda: self.engine.insert_media(self.media, 20 * SECOND),
        ):
            with self.assertRaises(TimelineError):
                action()
        self.assertEqual(len(self.project.timeline.clips), 1)
        self.assertEqual(clip.duration_us, 10 * SECOND)

    # -- titles ----------------------------------------------------------
    def test_overlapping_titles_get_separate_tracks(self) -> None:
        first = self.engine.insert_title("A", 0, 4 * SECOND)
        second = self.engine.insert_title("B", 2 * SECOND, 4 * SECOND)
        self.assertNotEqual(first.track, second.track)
        self.engine.remove_title(first.id)
        self.assertEqual(
            [title.id for title in self.project.timeline.title_clips], [second.id]
        )

    # -- persistence -----------------------------------------------------
    def test_project_round_trip_preserves_edit(self) -> None:
        clip = self.engine.insert_media(self.media, 0)
        self.engine.split_clip(clip.id, 4 * SECOND)
        self.engine.insert_title("Bonjour", SECOND, 2 * SECOND)
        restored = Project.from_dict(self.project.to_dict())
        self.assertEqual(restored.to_dict()["timeline"], self.project.to_dict()["timeline"])
        self.assertEqual(restored.timeline.duration_us, self.project.timeline.duration_us)


if __name__ == "__main__":
    unittest.main()
