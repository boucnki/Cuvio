"""V0.4.9.4 — mise en page mot par mot (taille, graisse, couleur, fondu, balayage)."""
from __future__ import annotations

import os
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest import mock

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtWidgets import QApplication

from cuvio.core.models import Project, SubtitleCue, SubtitleWord
from cuvio.core.subtitle_styles import SUBTITLE_STYLES, subtitle_style_definition
from cuvio.engines import subtitle_render as sr

TEXT = "Il faut aller voir un interne\npour se faire soigner"


def _project(style_id="emphasis", parameters=None, effect=None, size=(1080, 1920),
             fps=(30, 1), text=TEXT, step=250_000) -> Project:
    project = Project()
    project.settings.width, project.settings.height = size
    project.settings.fps_numerator, project.settings.fps_denominator = fps
    definition = subtitle_style_definition(style_id)
    for key, value in definition.track_values().items():
        setattr(project.subtitle_track, key, value)
    project.subtitle_track.style = definition.title_style()
    project.subtitle_track.burn_in = True
    project.subtitle_track.style_parameters.update(parameters or {})
    if effect is not None:
        project.subtitle_track.word_effect = effect
    project.subtitle_track.clamp()
    words = sr.caption_words(text)
    project.subtitles = [SubtitleCue(
        0, max(1_000_000, step * len(words) + 400_000), text,
        words=[SubtitleWord(w, i * step, (i + 1) * step) for i, w in enumerate(words)],
    )]
    return project


class KeywordAndCaseTests(unittest.TestCase):
    def test_automatic_keywords_skip_small_words(self) -> None:
        self.assertEqual(sr.caption_keywords("on va tout casser"), [3])
        self.assertEqual(sr.caption_keywords("mais le son n'est pas forcément bien"), [5])
        self.assertEqual(sr.caption_keywords("il a gagné 1000 euros"), [3])
        self.assertEqual(sr.caption_keywords("on *va* tout *casser*", 1), [1, 3])
        self.assertEqual(sr.caption_keywords("on y va", 1), [])
        self.assertEqual(sr.caption_keywords("voilà une grosse surprise incroyable", 2), [3, 4])
        self.assertEqual(sr.caption_keywords("voilà une grosse surprise", 0), [])

    def test_title_case(self) -> None:
        self.assertEqual(sr.title_case_text("l'homme est peut-être là\nc'est parti"),
                         "L'homme Est Peut-Être Là\nC'est Parti")
        project = _project("clean", {"title_case": True})
        layer = sr.subtitle_title_layer(project, project.subtitles[0])
        self.assertEqual(layer.text.split("\n")[1], "Pour Se Faire Soigner")

    def test_only_emphasis_changes_among_existing_styles(self) -> None:
        # The 17 original styles: only Emphasis uses the layout engine.
        active = [d.style_id for d in SUBTITLE_STYLES[:17]
                  if sr.layout_parameters(_project(d.style_id))["active"]]
        self.assertEqual(active, ["emphasis"])
        self.assertEqual(subtitle_style_definition("emphasis").parameters["keyword_scale"], 1.5)
        self.assertEqual(subtitle_style_definition("emphasis").parameters["keyword_grow_ms"], 160)


class LayoutStateTests(unittest.TestCase):
    def test_states_cover_the_caption_and_describe_every_word(self) -> None:
        for effect in ("none", "highlight", "karaoke", "pending", "reveal", "typewriter", "emphasis"):
            with self.subTest(effect=effect):
                project = _project(parameters={"word_fade_ms": 150}, effect=effect)
                cue = project.subtitles[0]
                states = sr.subtitle_word_states(project, cue)
                self.assertEqual(states[0][0], cue.start_us)
                self.assertEqual(states[-1][1], cue.end_us)
                for (_a, end, _s), (start, _b, _t) in zip(states, states[1:]):
                    self.assertEqual(end, start)
                for _a, _b, state in states:
                    self.assertEqual(len(state["words"]), 10)
                    self.assertEqual(len(state["attrs"]), 10)
                layers = sr.subtitle_cue_layers(project, cue)
                self.assertTrue(all(l._subtitle_render["engine"] == "layout" for l in layers))

    def test_keyword_attributes(self) -> None:
        project = _project(parameters={"keyword_scale": 2.0, "keyword_weight": 900,
                                       "keyword_italic": True, "other_scale": 0.6,
                                       "keyword_grow_ms": 0})
        _a, _b, state = sr.subtitle_word_states(project, project.subtitles[0])[0]
        self.assertEqual(state["keywords"], [5])                  # « interne »
        self.assertEqual(state["attrs"][5], [2.0, 900, True])
        self.assertEqual(state["attrs"][0], [0.6, 0, None])       # same line
        self.assertEqual(state["attrs"][6], [1.0, 0, None])       # other line

    def test_keyword_grows_when_it_is_spoken(self) -> None:
        project = _project(parameters={"keyword_scale": 2.0, "keyword_weight": 900,
                                       "keyword_italic": True, "other_scale": 0.6,
                                       "keyword_grow_ms": 160,
                                       # re-rendered growth (visual by default since V0.4.9.9)
                                       "grow_visual": False})
        cue = project.subtitles[0]
        states = sr.subtitle_word_states(project, cue)
        spoken_at = 5 * 250_000                     # « interne » is the 6th word
        keyword = [(begin, state["attrs"][5]) for begin, _end, state in states]
        before = [attr for begin, attr in keyword if begin < spoken_at]
        during = [attr for begin, attr in keyword if spoken_at <= begin < spoken_at + 160_000]
        after = [attr for begin, attr in keyword if begin >= spoken_at + 160_000]
        # Before it is spoken: the normal size, the normal weight, upright.
        self.assertTrue(before)
        self.assertTrue(all(attr == [1.0, 0, None] for attr in before))
        # It grows over ~160 ms (with a small overshoot), never beyond 2.0 × 1.15.
        self.assertGreaterEqual(len(during), 3)
        self.assertTrue(all(1.0 <= attr[0] <= 2.0 * 1.15 for attr in during))
        self.assertEqual(during[0][0], 1.0)
        self.assertGreater(max(attr[0] for attr in during), 1.5)
        self.assertTrue(all(attr[1:] == [900, True] for attr in during[1:]))
        # Then it stays at full size until the end of the caption.
        self.assertTrue(all(attr == [2.0, 900, True] for attr in after))
        # The other words of its line shrink together with it.
        others = [state["attrs"][0][0] for _b, _e, state in states]
        self.assertEqual(others[0], 1.0)
        self.assertEqual(others[-1], 0.6)
        # Every slice stays on the frame grid of the sequence.
        snap, _frame = sr._frame_snapper(project)
        for layer in sr.subtitle_cue_layers(project, cue):
            self.assertEqual(snap(layer.timeline_start_us), layer.timeline_start_us)

    def test_without_grow_the_keyword_is_big_from_the_start(self) -> None:
        project = _project(parameters={"keyword_scale": 2.0, "keyword_grow_ms": 0}, effect="none")
        _a, _b, state = sr.subtitle_word_states(project, project.subtitles[0])[0]
        self.assertEqual(state["attrs"][5][0], 2.0)

    def test_pending_fade_is_progressive(self) -> None:
        # Short caption: a long one is held to the image budget (V0.4.9.8).
        project = _project("social_pop", {"word_fade_ms": 200}, text="un deux trois quatre")
        states = sr.subtitle_word_states(project, project.subtitles[0])
        second = [state["words"][1] for _a, _b, state in states]
        mixes = [word[2] for word in second]
        self.assertEqual(second[0][:2], ["pending", "base"])
        self.assertEqual(mixes[0], 0.0)
        self.assertEqual(mixes[-1], 1.0)
        self.assertTrue(all(a <= b for a, b in zip(mixes, mixes[1:])))
        self.assertGreater(len({m for m in mixes if 0 < m < 1}), 2)  # real steps
        # Layers still switch on the frame grid.
        snap, _frame = sr._frame_snapper(project)
        for layer in sr.subtitle_cue_layers(project, project.subtitles[0]):
            self.assertEqual(snap(layer.timeline_start_us), layer.timeline_start_us)

    def test_sweep_moves_left_to_right(self) -> None:
        project = _project(parameters={"keyword_sweep_ms": 400})
        states = sr.subtitle_word_states(project, project.subtitles[0])
        sweeps = [state["words"][5][6] for _a, _b, state in states]
        self.assertEqual(sweeps[0], 0.0)
        self.assertEqual(sweeps[-1], 1.0)
        self.assertTrue(all(a <= b for a, b in zip(sweeps, sweeps[1:])))
        self.assertEqual(states[-1][2]["words"][5][5], "accent")

    def test_without_word_timings_the_keyword_is_lit(self) -> None:
        project = _project()
        project.subtitles[0].words = []
        layers = sr.subtitle_cue_layers(project, project.subtitles[0])
        self.assertEqual(len(layers), 1)
        state = layers[0]._subtitle_render["state"]
        self.assertEqual(state[5][1:3], ["accent", 1.0])

    def test_band_sample_is_taller_for_layout(self) -> None:
        project = _project()
        layer = sr.subtitle_cue_layers(project, project.subtitles[0])[0]
        sample = sr.band_sample_layer(layer, 2)
        self.assertEqual(sample.text.count("\n"), 2)  # one more line than asked
        self.assertGreaterEqual(sample._subtitle_render["attrs"][0][0], 1.5)
        plain = sr.band_sample_layer(sr.subtitle_title_layer(project, project.subtitles[0]), 2)
        self.assertIsNone(plain._subtitle_render)


def _ink(image, threshold=120):
    import numpy as np

    ys, xs = np.nonzero(image[:, :, 3] > threshold)
    return xs, ys


class LayoutRenderTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.app = QApplication.instance() or QApplication([])
        from cuvio.services.bundled_fonts import ensure_bundled_fonts_registered
        from cuvio.services.title_texture_cache import (
            QtTitleTextureRenderer, SoftEffectsTitleRenderer, TitleTextureCache,
        )

        ensure_bundled_fonts_registered()
        cls.cache = TitleTextureCache(
            tempfile.mkdtemp(), SoftEffectsTitleRenderer(QtTitleTextureRenderer())
        )

    def _image(self, layer, settings):
        import numpy as np
        from PySide6.QtGui import QImage

        descriptor = self.cache.descriptor(layer, settings)
        image = QImage(str(descriptor.path)).convertToFormat(QImage.Format.Format_ARGB32)
        data = np.frombuffer(image.constBits(), np.uint8).reshape(
            image.height(), image.bytesPerLine()
        )[:, : image.width() * 4].reshape(image.height(), image.width(), 4)
        return data.copy()

    def test_keyword_is_bigger_and_shares_the_baseline(self) -> None:
        import numpy as np

        text = "LE BRUIT DOMINE"   # no descender, keyword « DOMINE »
        project = _project("emphasis", {"keyword_scale": 1.8, "keyword_grow_ms": 0},
                           effect="none", text=text)
        project.subtitle_track.style_parameters["keyword_count"] = 1
        layer = sr.subtitle_cue_layers(project, project.subtitles[0])[0]
        image = self._image(layer, project.settings)
        alpha = image[:, :, 3] > 120
        # Without outline: compare the white fill only.
        fill = alpha & (image[:, :, :3].min(axis=2) > 200)
        columns = fill.any(axis=0)
        from cuvio.services.subtitle_word_render import _runs

        runs = _runs(columns)
        heights, bottoms = [], []
        for x0, x1 in runs:
            rows = fill[:, x0:x1].any(axis=1).nonzero()[0]
            heights.append(rows[-1] - rows[0] + 1)
            bottoms.append(rows[-1])
        self.assertGreater(max(heights), min(heights) * 1.6)
        self.assertLessEqual(max(bottoms) - min(bottoms), 2)   # one baseline

    def test_long_keyword_shrinks_to_fit_the_width(self) -> None:
        project = _project("clean", {"keyword_scale": 3.0}, effect="none",
                           text="anticonstitutionnellement", size=(1080, 1920))
        layer = sr.subtitle_cue_layers(project, project.subtitles[0])[0]
        image = self._image(layer, project.settings)
        xs, _ys = _ink(image)
        self.assertLessEqual(xs.max() - xs.min(), 1080 * 0.8 + 4)

    def test_lines_wrap_inside_the_maximum_width(self) -> None:
        project = _project("clean", {"keyword_scale": 2.0}, effect="none",
                           text="voici une phrase vraiment beaucoup trop longue pour tenir")
        layer = sr.subtitle_cue_layers(project, project.subtitles[0])[0]
        image = self._image(layer, project.settings)
        xs, ys = _ink(image)
        self.assertLessEqual(xs.max() - xs.min(), 1080 * 0.8 + 4)
        self.assertGreater(ys.max() - ys.min(), 200)  # several lines

    def test_fade_and_sweep_images_change_smoothly(self) -> None:
        import numpy as np

        project = _project(parameters={"keyword_sweep_ms": 400, "keyword_grow_ms": 0})
        images = [self._image(l, project.settings) for l in sr.renderable_subtitle_titles(project)]
        self.assertEqual(len({i.shape for i in images}), 1)  # stable canvas
        yellow = [int(((i[:, :, 2] > 200) & (i[:, :, 0] < 80)).sum()) for i in images]
        self.assertEqual(yellow[0], 0)
        self.assertTrue(all(a <= b for a, b in zip(yellow, yellow[1:])))
        self.assertGreater(len(set(yellow)), 3)

    def test_the_keyword_really_gets_bigger_in_the_image(self) -> None:
        from cuvio.services.subtitle_word_render import _runs

        text = "LE BRUIT DOMINE"
        project = _project("clean", {"keyword_scale": 2.0, "keyword_grow_ms": 160},
                           effect="none", text=text, step=500_000)
        layers = sr.renderable_subtitle_titles(project)
        heights = []
        for layer in layers:
            image = self._image(layer, project.settings)
            fill = image[:, :, 3] > 200
            runs = _runs(fill.any(axis=0))
            last = runs[-1]                                   # « DOMINE » (last glyph)
            rows = fill[:, last[0]:last[1]].any(axis=1).nonzero()[0]
            heights.append(int(rows[-1] - rows[0] + 1))
        self.assertGreater(len(layers), 3)
        self.assertLess(heights[0], heights[-1] * 0.65)       # small, then big
        self.assertEqual(len({self._image(l, project.settings).shape[1] for l in layers[-1:]}), 1)

    def test_background_and_pill_under_the_words(self) -> None:
        project = _project("social_pop", {"keyword_scale": 1.4}, effect="karaoke")
        layers = sr.renderable_subtitle_titles(project)
        image = self._image(layers[2], project.settings)
        white = (image[:, :, :3].min(axis=2) > 240) & (image[:, :, 3] > 250)
        blue = (image[:, :, 0] > 150) & (image[:, :, 2] < 60) & (image[:, :, 3] > 200)
        self.assertGreater(white.sum(), 10_000)   # the bubble
        self.assertGreater(blue.sum(), 500)       # the pill


@unittest.skipUnless(shutil.which("ffmpeg"), "FFmpeg requis")
class ExportMatchesPlayerTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.app = QApplication.instance() or QApplication([])

    def test_layout_export_matches_player(self) -> None:
        import numpy as np
        from PySide6.QtGui import QImage

        from cuvio.core.models import MediaAsset, TimelineClip
        from cuvio.engines.export_engine import ExportEngine, ExportSettings
        from cuvio.infrastructure.ffmpeg_tools import FFmpegTools
        from cuvio.services.title_texture_cache import (
            QtTitleTextureRenderer, SoftEffectsTitleRenderer, TitleTextureCache,
        )

        directory = Path(tempfile.mkdtemp())
        source = directory / "black.mp4"
        subprocess.run(
            ["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i",
             "color=c=black:s=360x640:r=30:d=3", "-c:v", "libx264",
             "-pix_fmt", "yuv420p", str(source)],
            check=True,
        )
        project = _project(parameters={"keyword_sweep_ms": 300, "keyword_scale": 2.0},
                           size=(360, 640))
        project.media = {"m": MediaAsset(
            id="m", source_path=str(source), filename=source.name, duration_us=3_000_000,
            width=360, height=640, fps_numerator=30, fps_denominator=1,
            video_codec="h264", has_audio=False,
        )}
        project.timeline.clips = [TimelineClip(
            id="c", media_id="m", timeline_start_us=0, source_in_us=0,
            source_out_us=3_000_000, track=0,
        )]
        cache = TitleTextureCache(directory / "textures",
                                  SoftEffectsTitleRenderer(QtTitleTextureRenderer()))
        engine = ExportEngine(FFmpegTools.locate(), cache)
        engine.subtitle_track_cache.root = directory / "tracks"
        settings = ExportSettings(
            key="t", label="t", description="", width=360, height=640,
            fps_numerator=30, fps_denominator=1, audio_sample_rate=48_000,
            preset="ultrafast", crf=12,
        )
        output = directory / "out.mp4"
        project.subtitle_track.entry_animation = "none"
        engine.export(project, output, settings=settings)

        def bright(image):
            ys, xs = np.nonzero(image.max(axis=2) > 140)
            return (xs.min(), ys.min(), xs.max(), ys.max()) if len(xs) else None

        for seconds in (0.2, 1.45, 2.5):
            raw = subprocess.run(
                ["ffmpeg", "-v", "error", "-ss", f"{seconds}", "-i", str(output),
                 "-frames:v", "1", "-f", "rawvideo", "-pix_fmt", "rgb24", "-"],
                capture_output=True, check=True,
            ).stdout
            got = np.frombuffer(raw, np.uint8).reshape(640, 360, 3)
            layer, = sr.active_subtitle_titles(project, round(seconds * 1_000_000))
            descriptor = cache.descriptor(layer, project.settings)
            texture = QImage(str(descriptor.path)).convertToFormat(QImage.Format.Format_RGBA8888)
            expected = np.frombuffer(texture.constBits(), np.uint8).reshape(
                texture.height(), texture.bytesPerLine()
            )[:, : texture.width() * 4].reshape(texture.height(), texture.width(), 4)
            canvas = np.zeros((640, 360, 3), np.float32)
            x = round((360 - descriptor.width) / 2 + layer.position_x)
            y = round((640 - descriptor.height) / 2 + layer.position_y)
            region = canvas[max(0, y):y + descriptor.height, max(0, x):x + descriptor.width]
            crop = expected[max(0, -y): max(0, -y) + region.shape[0],
                            max(0, -x): max(0, -x) + region.shape[1]]
            region[:] = crop[:, :, :3] + region * (1 - crop[:, :, 3:4] / 255.0)
            want = bright(canvas.astype(np.uint8))
            have = bright(got)
            self.assertIsNotNone(have, seconds)
            for a, b in zip(want, have):
                self.assertLessEqual(abs(int(a) - int(b)), 3, (seconds, want, have))


class MonitorFallbackTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.app = QApplication.instance() or QApplication([])

    def test_playback_keeps_the_previous_look_while_the_next_image_renders(self) -> None:
        from cuvio.ui.video_monitor import FrameCanvas

        project = _project("social_pop", {"word_fade_ms": 150})
        first, second = sr.renderable_subtitle_titles(project)[:2]
        canvas = FrameCanvas()
        canvas._project = project
        entry = ("image",)
        canvas._remember_subtitle_image(first, entry)
        canvas._playing = True
        with mock.patch.object(canvas, "_queue_subtitle_texture_warmup") as queue:
            self.assertIs(canvas._title_image(second), entry)
        queue.assert_called_once()


class ControlsTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.app = QApplication.instance() or QApplication([])

    def test_gallery_layout_controls(self) -> None:
        from cuvio.controllers.app_controller import AppController
        from cuvio.ui.subtitle_style_gallery import SubtitleStyleGallery

        playback = mock.MagicMock()
        playback.timeline_position_us = 0
        controller = AppController(playback)
        gallery = SubtitleStyleGallery()
        gallery.trackChangeRequested.connect(controller.set_subtitle_track_settings)
        gallery.trackChangeRequested.connect(lambda _v: gallery.set_project(controller.project))
        gallery.set_project(controller.project)
        self.assertEqual(gallery.keyword_size_input.value(), 100)
        gallery.keyword_size_input.setValue(180)
        self.assertFalse(gallery.grow_checkbox.isChecked())
        gallery.grow_checkbox.setChecked(True)
        gallery.fade_checkbox.setChecked(True)
        gallery.sweep_checkbox.setChecked(True)
        gallery.title_case_checkbox.setChecked(True)
        parameters = controller.project.subtitle_track.style_parameters
        self.assertEqual(parameters["keyword_scale"], 1.8)
        self.assertEqual(parameters["keyword_grow_ms"], 160)
        self.assertEqual(parameters["word_fade_ms"], 150)
        self.assertEqual(parameters["keyword_sweep_ms"], 350)
        self.assertTrue(parameters["title_case"])
        controller.undo()
        self.assertNotIn("title_case", controller.project.subtitle_track.style_parameters)
        gallery.set_project(controller.project)
        self.assertFalse(gallery.title_case_checkbox.isChecked())
        self.assertTrue(gallery.sweep_checkbox.isChecked())


if __name__ == "__main__":
    unittest.main()
