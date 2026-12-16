"""V0.4.9.1 — optimisation et finitions des sous-titres."""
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

from cuvio.core.models import SubtitleCue, SubtitleWord


def _project(style="spin", effect="karaoke", count=4):
    from test_subtitles_v0490 import _project as base

    project = base(style, effect=effect)
    cues = []
    for index in range(count):
        start = index * 1_000_000
        words = ["Salut", "tout", "le", f"n{index}"]
        cues.append(SubtitleCue(
            start, start + 900_000, " ".join(words),
            words=[SubtitleWord(w, start + k * 200_000, start + (k + 1) * 200_000)
                   for k, w in enumerate(words)],
        ))
    project.subtitles = cues
    return project


def _frames(path: Path, times: list[float], size=(360, 640)):
    import numpy as np

    result = []
    for seconds in times:
        raw = subprocess.run(
            ["ffmpeg", "-v", "error", "-ss", f"{seconds}", "-i", str(path), "-frames:v", "1",
             "-f", "rawvideo", "-pix_fmt", "rgba", "-"],
            capture_output=True, check=True,
        ).stdout
        result.append(np.frombuffer(raw, np.uint8))
    return result


@unittest.skipUnless(shutil.which("ffmpeg") and shutil.which("ffprobe"), "FFmpeg requis")
class TrackEncodingTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.app = QApplication.instance() or QApplication([])

    def _prepare(self, project, use_av: bool):
        import builtins

        from cuvio.services.subtitle_track_cache import SubtitleTrackVideoCache
        from cuvio.services.title_texture_cache import (
            QtTitleTextureRenderer, SoftEffectsTitleRenderer, TitleTextureCache,
        )

        directory = Path(tempfile.mkdtemp())
        textures = TitleTextureCache(directory / "tex", SoftEffectsTitleRenderer(QtTitleTextureRenderer()))
        cache = SubtitleTrackVideoCache(directory / "tracks")
        real_import = builtins.__import__

        def no_av(name, *args, **kwargs):
            if name == "av":
                raise ImportError("av disabled for the test")
            return real_import(name, *args, **kwargs)

        with mock.patch.object(type(project.timeline), "duration_us",
                               new_callable=mock.PropertyMock, return_value=4_000_000):
            if use_av:
                output = cache.prepare(project, textures, "ffmpeg")
            else:
                with mock.patch("builtins.__import__", side_effect=no_av):
                    output = cache.prepare(project, textures, "ffmpeg")
        return output

    def test_variable_rate_track_equals_constant_rate_track(self) -> None:
        try:
            import av  # noqa: F401
        except ImportError:
            self.skipTest("PyAV absent")
        project = _project()
        sparse = self._prepare(project, True)
        dense = self._prepare(project, False)
        count = lambda path: int(subprocess.run(  # noqa: E731
            ["ffprobe", "-v", "error", "-count_frames", "-select_streams", "v",
             "-show_entries", "stream=nb_read_frames", "-of", "csv=p=0", str(path)],
            capture_output=True, text=True,
        ).stdout.strip())
        self.assertEqual(count(dense), 120)          # 4 s at 30 i/s
        self.assertLess(count(sparse), count(dense))  # only the changes
        # Decoded on the 30 i/s grid (what the export overlay does: the
        # latest image at each frame), both tracks are identical.
        def grid(path):
            return subprocess.run(
                ["ffmpeg", "-v", "error", "-i", str(path), "-vf", "fps=30",
                 "-frames:v", "120", "-f", "rawvideo", "-pix_fmt", "rgba", "-"],
                capture_output=True, check=True,
            ).stdout
        self.assertEqual(grid(sparse), grid(dense))


class ExportDialogTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.app = QApplication.instance() or QApplication([])

    def test_burn_choice_and_sidecar(self) -> None:
        from cuvio.services.subtitle_service import load_subtitles
        from cuvio.ui.export_dialog import ExportDialog

        project = _project()
        engine = mock.MagicMock()
        with tempfile.TemporaryDirectory() as directory:
            output = Path(directory) / "film.mp4"
            dialog = ExportDialog(engine, project, output)
            self.assertTrue(dialog.burn_checkbox.isChecked())
            dialog.burn_checkbox.setChecked(False)
            dialog.sidecar_checkbox.setChecked(True)
            dialog.sidecar_format.setCurrentIndex(1)
            # V0.6.1: the dialog prepares queue jobs; the queue writes the sidecar.
            from cuvio.services.export_queue import ExportQueue

            jobs = dialog.build_jobs()
            exported_project = jobs[0].project
            self.assertFalse(exported_project.subtitle_track.burn_in)
            self.assertTrue(project.subtitle_track.burn_in)  # project untouched
            output.write_bytes(b"x")
            ExportQueue(lambda: None)._write_sidecar(jobs[0])
            sidecar = output.with_suffix(".vtt")
            self.assertTrue(sidecar.is_file())
            self.assertEqual(len(load_subtitles(sidecar)), 4)

    def test_no_subtitle_controls_without_subtitles(self) -> None:
        from cuvio.core.models import Project
        from cuvio.ui.export_dialog import ExportDialog

        dialog = ExportDialog(mock.MagicMock(), Project(), Path(tempfile.gettempdir()) / "x.mp4")
        self.assertTrue(dialog.burn_checkbox.isHidden())
        self.assertIsNone(dialog.sidecar_path("x.mp4"))


class InterfaceTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.app = QApplication.instance() or QApplication([])

    def test_inspector_stays_narrow_and_position_presets(self) -> None:
        from cuvio.controllers.app_controller import AppController
        from cuvio.ui.clip_inspector_widget import SubtitleInspectorPage
        from cuvio.ui.subtitle_style_gallery import SubtitleStyleGallery

        page = SubtitleInspectorPage()
        self.assertLessEqual(page.minimumSizeHint().width(), 300)
        playback = mock.MagicMock()
        playback.timeline_position_us = 0
        controller = AppController(playback)
        gallery = SubtitleStyleGallery()
        gallery.trackChangeRequested.connect(controller.set_subtitle_track_settings)
        gallery.set_project(controller.project)
        gallery.position_buttons[15.0].click()
        self.assertEqual(controller.project.subtitle_track.position_y_percent, 15.0)

    def test_subtitle_window_skips_unchanged_projects(self) -> None:
        from cuvio.ui.subtitle_window import SubtitleWindow

        project = _project(count=50)
        window = SubtitleWindow()
        window.set_project(project)
        with mock.patch.object(SubtitleCue, "to_dict", side_effect=AssertionError("serialised")):
            window.set_project(project)  # same cue objects: no serialisation
        project.subtitles = list(project.subtitles[:10])
        window.set_project(project)
        self.assertEqual(window.table.rowCount(), 10)


if __name__ == "__main__":
    unittest.main()
