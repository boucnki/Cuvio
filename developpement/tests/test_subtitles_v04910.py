"""V0.4.9.10 — captions follow the clips (trim, cut, move, delete, speed)."""
from __future__ import annotations

import os
import unittest
from unittest import mock

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from cuvio.core.models import MediaAsset, SubtitleCue, SubtitleWord, TimelineClip

S = 1_000_000


def _cue(text: str, start: float, step: float = 0.25) -> SubtitleCue:
    words = text.split()
    return SubtitleCue(
        int(start * S), int((start + step * len(words)) * S), text,
        words=[SubtitleWord(w, int((start + i * step) * S), int((start + (i + 1) * step) * S))
               for i, w in enumerate(words)],
    )


def _controller(clips=None):
    from cuvio.controllers.app_controller import AppController

    playback = mock.MagicMock()
    playback.timeline_position_us = 0
    controller = AppController(playback)
    project = controller.project
    for media_id in ("a", "b"):
        project.media[media_id] = MediaAsset(
            id=media_id, source_path=f"/tmp/{media_id}.mp4", filename=f"{media_id}.mp4",
            duration_us=60 * S, width=1080, height=1920, fps_numerator=30, fps_denominator=1,
            video_codec="h264", has_audio=True,
        )
    project.timeline.clips = clips or [
        TimelineClip(id="A", media_id="a", timeline_start_us=0, source_in_us=10 * S,
                     source_out_us=16 * S, track=0),
        TimelineClip(id="B", media_id="b", timeline_start_us=6 * S, source_in_us=0,
                     source_out_us=6 * S, track=0),
    ]
    controller.timeline_engine.set_timeline(project.timeline)
    project.subtitles = [
        _cue("un deux trois", 1.0),       # in A
        _cue("quatre cinq six", 4.0),     # in A, near its end
        _cue("sept huit neuf", 7.0),      # in B
        _cue("dix onze", 10.0),           # in B
    ]
    return controller


def _texts(controller):
    return [(c.text, round(c.start_us / S, 3), round(c.end_us / S, 3))
            for c in controller.project.subtitles]


class FollowTests(unittest.TestCase):
    def test_moving_a_clip_moves_its_captions(self) -> None:
        controller = _controller()
        controller.move_clips(["B"], "B", 8 * S)
        texts = _texts(controller)
        self.assertIn(("sept huit neuf", 9.0, 9.75), texts)
        self.assertIn(("dix onze", 12.0, 12.5), texts)
        self.assertIn(("un deux trois", 1.0, 1.75), texts)   # A untouched
        controller.undo()
        self.assertIn(("sept huit neuf", 7.0, 7.75), _texts(controller))

    def test_cutting_a_clip_changes_nothing(self) -> None:
        controller = _controller()
        before = _texts(controller)
        controller.split_at(int(1.5 * S), ["A"])   # cut in the middle of a caption
        self.assertEqual(len(controller.project.timeline.clips), 3)
        self.assertEqual(_texts(controller), before)

    def test_trimming_the_start_removes_the_cut_words(self) -> None:
        controller = _controller()
        controller.trim_start("A", int(11.5 * S))   # cuts 1.5 s at the start of A
        texts = _texts(controller)
        # The start of A (media 10–11.5 s) is cut, the rest stays in place:
        # « un deux » (media 11.0–11.5 s) disappear, « trois » stays at 1.5 s.
        self.assertIn(("trois", 1.5, 1.75), texts)
        self.assertIn(("quatre cinq six", 4.0, 4.75), texts)
        self.assertTrue(all(c.words_match_text() for c in controller.project.subtitles))

    def test_trimming_the_end_removes_captions_cut_away(self) -> None:
        controller = _controller()
        controller.trim_end("A", 14 * S)   # A keeps media 10–14 s = timeline 0–4 s
        texts = [t for t, _a, _b in _texts(controller)]
        self.assertIn("un deux trois", texts)
        self.assertNotIn("quatre cinq six", texts)

    def test_deleting_a_clip_deletes_its_captions(self) -> None:
        controller = _controller()
        controller.delete_clips(["B"])
        texts = [t for t, _a, _b in _texts(controller)]
        self.assertEqual(texts, ["un deux trois", "quatre cinq six"])
        controller.undo()
        self.assertEqual(len(controller.project.subtitles), 4)

    def test_ripple_delete_pulls_the_following_captions(self) -> None:
        controller = _controller()
        controller.delete_clips(["A"], ripple=True)
        texts = _texts(controller)
        self.assertEqual([t for t, _a, _b in texts], ["sept huit neuf", "dix onze"])
        self.assertEqual(texts[0][1], 1.0)

    def test_speed_scales_the_captions(self) -> None:
        controller = _controller()
        controller.set_clip_speed("B", 200.0)
        texts = _texts(controller)
        self.assertIn(("sept huit neuf", 6.5, 6.875), texts)

    def test_locked_track_does_not_follow(self) -> None:
        controller = _controller()
        controller.project.subtitle_track.locked = True
        controller.move_clips(["B"], "B", 8 * S)
        self.assertIn(("sept huit neuf", 7.0, 7.75), _texts(controller))

    def test_captions_over_no_clip_stay(self) -> None:
        controller = _controller()
        controller.project.subtitles.append(_cue("plus loin", 20.0))
        controller.move_clips(["B"], "B", 8 * S)
        self.assertIn(("plus loin", 20.0, 20.5), _texts(controller))


class GrowToggleTests(unittest.TestCase):
    def test_unchecking_grow_brings_the_keyword_back(self) -> None:
        from PySide6.QtWidgets import QApplication

        from cuvio.core.subtitle_styles import subtitle_style_definition
        from cuvio.ui.subtitle_style_gallery import SubtitleStyleGallery

        QApplication.instance() or QApplication([])
        controller = _controller()
        controller.set_subtitle_track_settings(subtitle_style_definition("podcast").track_values())
        gallery = SubtitleStyleGallery()
        gallery.trackChangeRequested.connect(controller.set_subtitle_track_settings)
        gallery.trackChangeRequested.connect(lambda _v: gallery.set_project(controller.project))
        gallery.set_project(controller.project)
        self.assertTrue(gallery.grow_checkbox.isChecked())
        gallery.grow_checkbox.setChecked(False)
        params = controller.project.subtitle_track.style_parameters
        self.assertEqual((params["keyword_grow_ms"], params["keyword_scale"], params["other_scale"]),
                         (0, 1.0, 1.0))
        self.assertEqual(gallery.keyword_size_input.value(), 100)
        gallery.grow_checkbox.setChecked(True)
        params = controller.project.subtitle_track.style_parameters
        self.assertEqual(params["keyword_scale"], 2.0)
        self.assertEqual(params["other_scale"], 0.6)


if __name__ == "__main__":
    unittest.main()
