"""Titre derrière la personne (V0.12.2)."""

from __future__ import annotations

import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from cuvio.core.models import Project, TimelineClip
from cuvio.core.models.media import MediaAsset
from cuvio.core.models.title import TitleClip

S = 1_000_000


def _project() -> Project:
    project = Project()
    project.settings.width, project.settings.height = 1920, 1080
    project.media["m"] = MediaAsset.from_dict({
        "id": "m", "source_path": __file__, "filename": "v.mp4", "duration_us": 9 * S,
        "width": 1920, "height": 1080, "fps_numerator": 30, "fps_denominator": 1,
        "has_video": True, "has_audio": True})
    project.timeline.clips.append(TimelineClip(
        id="c", media_id="m", timeline_start_us=0, source_in_us=0, source_out_us=4 * S,
        subject_key="ab" * 20, subject_mode="original"))
    project.timeline.clips.append(TimelineClip(
        id="d", media_id="m", timeline_start_us=4 * S, source_in_us=0, source_out_us=2 * S,
        subject_key="cd" * 20))
    project.timeline.title_clips.append(TitleClip(
        id="t", text="DERRIÈRE", timeline_start_us=S, duration_us=2 * S, behind_subject=True))
    project.timeline.title_clips.append(TitleClip(
        id="u", text="DEVANT", timeline_start_us=0, duration_us=6 * S))
    return project


class _Masks:
    def __enter__(self):
        from cuvio.services import subject_cutout_service as scs

        self.folder = tempfile.TemporaryDirectory()
        self.service = scs.SubjectCutoutService(cache_root=Path(self.folder.name))
        for key in ("ab" * 20, "cd" * 20):
            self.service.mask_path(key).write_bytes(b"x" * 600)
            self.service.meta_path(key).write_text(json.dumps(
                {"cache_version": scs.CACHE_VERSION, "start_us": 0, "end_us": 9 * S,
                 "rate": 60, "width": 960, "height": 540}), encoding="utf-8")
        self.patch = mock.patch.object(scs, "_SHARED", self.service)
        self.patch.start()
        return self.service

    def __exit__(self, *args):
        self.patch.stop()
        self.folder.cleanup()


class ModelTests(unittest.TestCase):
    def test_title_flag_round_trip(self) -> None:
        title = TitleClip(id="t", behind_subject=True)
        self.assertTrue(TitleClip.from_dict(title.to_dict()).behind_subject)
        self.assertNotIn("behind_subject", TitleClip(id="u").to_dict())

    def test_original_mode_changes_nothing_in_the_graph(self) -> None:
        clip = TimelineClip(id="c", media_id="m", timeline_start_us=0, source_in_us=0,
                            source_out_us=S, subject_mode="original", subject_key="ab")
        clip.clamp_layer()
        self.assertEqual(clip.subject_mode, "original")
        from cuvio.services.subject_cutout_service import subject_cutout_head

        graph: list[str] = []
        with _Masks():
            head = subject_cutout_head(graph, "[0:v]", clip, mock.MagicMock(is_image=False),
                                       seek_start_us=0, name="x")
        self.assertEqual((head, graph), ("[0:v]", []))


class LayerTests(unittest.TestCase):
    def test_virtual_person_track_only_under_behind_titles(self) -> None:
        from cuvio.engines.subject_layer import VIRTUAL_SUFFIX, with_subject_layer

        project = _project()
        with _Masks():
            plan = with_subject_layer(project)
        self.assertIsNotNone(plan.track)
        self.assertEqual(plan.behind_title_ids, frozenset({"t"}))
        virtual = [c for c in plan.project.timeline.clips if c.track == plan.track]
        self.assertEqual([c.id for c in virtual], ["c" + VIRTUAL_SUFFIX])  # « d » ne croise pas
        self.assertEqual(virtual[0].subject_mode, "transparent")
        self.assertTrue(virtual[0].muted)
        self.assertEqual(len(project.timeline.clips), 2)  # l'original n'est pas touché

    def test_nothing_without_masks_or_flag(self) -> None:
        from cuvio.engines.subject_layer import with_subject_layer

        project = _project()
        self.assertIsNone(with_subject_layer(project).track)  # masques absents
        project.timeline.title_clips[0].behind_subject = False
        with _Masks():
            self.assertIsNone(with_subject_layer(project).track)

    def test_track_layers_visibility_output(self) -> None:
        from cuvio.engines.layer_filters import TrackLayers

        layers = TrackLayers(width=64, height=36, fps="30/1", prefix="")
        graph: list[str] = []
        layers.add(graph, "seg0", "normal", 0, 30)
        layers.compose(graph, "vbase", 5, visibility_label="vis")
        text = ";".join(graph)
        self.assertIn("alphaextract,negate[vis]", text)


class GraphTests(unittest.TestCase):
    def test_export_puts_behind_titles_under_the_person(self) -> None:
        from cuvio.engines import export_presets as ep
        from cuvio.engines.export_engine import ExportEngine
        from cuvio.engines.subject_layer import with_subject_layer

        project = _project()
        with _Masks():
            plan = with_subject_layer(project)
            engine = ExportEngine()
            engine._subject_track = plan.track  # noqa: SLF001
            engine._behind_title_ids = plan.behind_title_ids  # noqa: SLF001
            settings = ep.build_export_settings(plan.project, ep.ExportChoice(),
                                                {"libx264": "libx264", "aac": "aac",
                                                 "h264_hw": None, "hevc_hw": None})
            with mock.patch.object(engine, "_title_descriptors",
                                   return_value=[("t", _descriptor()), ("u", _descriptor())]):
                script = engine._build_filter_script(plan.project, settings)  # noqa: SLF001
        behind = script.index("behind_title0")
        person = script.index("sc")  # détourage de la copie
        front = script.index("titles_title0")
        self.assertLess(behind, front)
        self.assertLess(person, front)
        self.assertEqual(script.count("titles_title"), script.count("titles_title0"))

    def test_preview_puts_visibility_in_alpha(self) -> None:
        from cuvio.services.live_preview_service import LivePreviewService

        project = _project()
        with _Masks():
            service = LivePreviewService()
            with mock.patch.object(service, "_write_filter_script",
                                   side_effect=lambda text: _keep(text)):
                service.build_video_command(project, 2 * S, hardware_decode=False,
                                            pixel_format="rgba", end_us=3 * S)
        self.assertIn("[subjbase][subjvis]alphamerge", _keep.text)


def _descriptor():
    return mock.MagicMock(width=200, height=80, raster_scale=1.0, frame_count=1,
                          atlas_columns=1)


def _keep(text: str):
    _keep.text = text
    path = Path(tempfile.gettempdir()) / "cuvio-test-script.txt"
    path.write_text(text, encoding="utf-8")
    return path


class CanvasTests(unittest.TestCase):
    def test_behind_title_hidden_where_the_person_is(self) -> None:
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        from PySide6.QtWidgets import QApplication

        QApplication.instance() or QApplication([])
        from PySide6.QtGui import QColor
        import numpy as np

        from cuvio.ui.video_monitor import FrameCanvas

        canvas = FrameCanvas()
        project = Project()
        project.settings.width, project.settings.height = 320, 180
        title = TitleClip(id="t", text="████████", timeline_start_us=0, duration_us=4 * S,
                          behind_subject=True)
        title.style.font_size_px = 120
        title.style.fill_rgba = (1.0, 0.0, 1.0, 1.0)
        project.timeline.title_clips.append(title)
        canvas.set_context(project, None, 0)
        frame = np.zeros((180, 320, 4), np.uint8)
        frame[..., 3] = 255
        frame[:, :160, 3] = 0          # la personne occupe la moitié gauche
        canvas.set_frame(frame.tobytes(), 320, 180, ("g", 0, 0))
        image = canvas.render_program_image(320, 180)
        self.assertIsNotNone(image)
        left = QColor(image.pixel(100, 90))
        right = QColor(image.pixel(220, 90))
        self.assertLess(left.red() + left.blue(), 60)      # titre caché derrière
        self.assertGreater(right.red() + right.blue(), 300)  # titre visible



class InspectorTests(unittest.TestCase):
    def test_checkbox_sends_flag_and_hint(self) -> None:
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        from PySide6.QtWidgets import QApplication

        QApplication.instance() or QApplication([])
        from cuvio.ui.text_panel_widget import TitleInspectorPage

        project = _project()
        page = TitleInspectorPage()
        page.set_title(project, "u")
        self.assertFalse(hasattr(page, "behind_subject_check"))   # V0.12.5 : case retirée
        self.assertTrue(page.behind_subject_hint.isHidden())
        page.set_title(project, "t")  # titre « derrière », masques absents
        self.assertIn("détoure", page.behind_subject_hint.text())


if __name__ == "__main__":
    unittest.main()
