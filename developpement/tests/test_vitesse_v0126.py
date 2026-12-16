"""V0.12.6 : export et moteur plus rapides (zoom animé, effets, morceaux)."""

from __future__ import annotations

import os
import sys
import unittest
from pathlib import Path
from unittest import mock

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
sys.path.insert(0, str(Path(__file__).resolve().parent))

from cuvio.core.clip_effects import ClipEffect  # noqa: E402
from cuvio.core.keyframes import PropertyKeyframe  # noqa: E402
from cuvio.core.models import Project, TimelineClip  # noqa: E402
from cuvio.core.models.media import MediaAsset  # noqa: E402
from cuvio.core.models.title import TitleClip  # noqa: E402

S = 1_000_000
ENCODERS = {"libx264": "libx264", "aac": "aac", "h264_hw": None, "hevc_hw": None}


def _project(width=1920, height=1080, scale=100.0, position_x=0.0, seconds=10) -> Project:
    project = Project()
    project.settings.width, project.settings.height = width, height
    project.settings.fps_numerator, project.settings.fps_denominator = 30, 1
    project.media["m"] = MediaAsset.from_dict({
        "id": "m", "source_path": __file__, "filename": "v.mp4", "duration_us": 60 * S,
        "width": 3840, "height": 2160, "fps_numerator": 30, "fps_denominator": 1,
        "has_video": True, "has_audio": True})
    project.timeline.clips.append(TimelineClip(
        id="c", media_id="m", timeline_start_us=0, source_in_us=0,
        source_out_us=seconds * S, scale_percent=scale, position_x=position_x))
    return project


def _zoom(clip: TimelineClip, start=100.0, end=130.0) -> None:
    clip.property_keyframes["scale_percent"] = [
        PropertyKeyframe(S, start, "linear"), PropertyKeyframe(3 * S, end, "linear")]


def _script(project: Project, preset: str = "project") -> str:
    from cuvio.engines import export_presets as ep
    from cuvio.engines.export_engine import ExportEngine

    engine = ExportEngine()
    settings = ep.build_export_settings(project, ep.ExportChoice(preset=preset), ENCODERS)
    with mock.patch.object(engine, "_title_descriptors", return_value=[]):
        return engine._build_filter_script(project, settings)  # noqa: SLF001


class AnimatedZoomTests(unittest.TestCase):
    def test_zoom_runs_in_yuv_on_the_useful_area(self) -> None:
        project = _project()
        _zoom(project.timeline.clips[0])
        script = _script(project)
        line = next(item for item in script.split(";\n") if "zoompan" in item)
        self.assertIn("format=yuv420p", line)
        self.assertIn("scale=iw*2:ih*2:flags=bicubic,zoompan", line)
        self.assertNotIn("format=rgba,pad=1920:1080", line)
        self.assertNotIn("[ecan0]", script)     # plus de toile RGBA transparente
        self.assertIn("trim=end_frame=300", line)

    def test_static_position_keeps_the_black_band(self) -> None:
        project = _project(position_x=200.0)
        _zoom(project.timeline.clips[0])
        line = next(item for item in _script(project).split(";\n") if "zoompan" in item)
        self.assertIn("crop=w=1720:h=1080:x=200:y=0,pad=w=1920:h=1080:x=200:y=0:color=black", line)

    def test_animated_position_keeps_the_previous_method(self) -> None:
        project = _project()
        clip = project.timeline.clips[0]
        _zoom(clip)
        clip.property_keyframes["position_x"] = [
            PropertyKeyframe(S, 0.0, "linear"), PropertyKeyframe(3 * S, 300.0, "linear")]
        script = _script(project)
        self.assertIn("[ecan0]", script)
        self.assertNotIn("scale=iw*2:ih*2", script)

    def test_upper_track_keeps_its_transparency(self) -> None:
        from cuvio.core.models.timeline import video_track_id

        project = _project()
        upper = TimelineClip(id="u", media_id="m", timeline_start_us=0, source_in_us=0,
                             source_out_us=5 * S, track=video_track_id(2))
        _zoom(upper)
        project.timeline.clips.append(upper)
        script = _script(project)
        self.assertEqual(script.count("scale=iw*2:ih*2"), 0)


class EffectSpeedTests(unittest.TestCase):
    def _chain(self, effects, height=1080):
        from cuvio.engines.clip_effect_filters import apply_clip_effects

        clip = _project().timeline.clips[0]
        clip.effects = effects
        graph: list[str] = []
        chain = apply_clip_effects(graph, ["[in]null"], clip, out_width=height * 16 // 9,
                                   out_height=height, namespace="t", fps=30.0)
        return graph, chain, clip

    def test_static_vignette_is_a_mask_computed_once(self) -> None:
        graph, chain, _clip = self._chain([ClipEffect(id="v", kind="vignette", amount=60.0)])
        text = ";".join(graph) + ";" + ",".join(chain)
        self.assertIn("trim=end_frame=1,lutrgb=r=255:g=255:b=255,vignette=", text)
        self.assertIn("blend=all_mode=multiply:repeatlast=1", text)
        self.assertNotIn("eval=frame", text)

    def test_large_blur_is_computed_at_quarter_size(self) -> None:
        graph, chain, _clip = self._chain([ClipEffect(id="f", kind="flou", amount=100.0)])
        text = ";".join(graph) + ";" + ",".join(chain)
        self.assertIn("scale=iw/4:ih/4:flags=area,gblur=sigma=3.5000:steps=2", text)
        self.assertIn("scale=w=rw:h=rh:flags=bicubic", text)

    def test_player_size_blur_is_unchanged(self) -> None:
        graph, chain, _clip = self._chain([ClipEffect(id="f", kind="flou", amount=100.0)], 270)
        text = ";".join(graph) + ";" + ",".join(chain)
        self.assertIn("gblur=sigma=3.5000:steps=2", text)
        self.assertNotIn("scale=iw/4", text)

    def test_animated_effect_is_cut_outside_its_active_span(self) -> None:
        from cuvio.engines.clip_effect_filters import apply_clip_effects

        clip = _project().timeline.clips[0]
        effect = ClipEffect(id="g", kind="decalage_rvb", amount=100.0)
        clip.effects = [effect]
        clip.property_keyframes[effect.property_name] = [
            PropertyKeyframe(int(1.0 * S), 0.0, "linear"),
            PropertyKeyframe(int(1.2 * S), 100.0, "linear"),
            PropertyKeyframe(int(1.6 * S), 0.0, "linear")]
        graph: list[str] = []
        chain = apply_clip_effects(graph, ["[in]null"], clip, out_width=1920,
                                   out_height=1080, namespace="t", fps=30.0)
        text = ";".join(graph) + ";" + ",".join(chain)
        self.assertIn("rgbashift=rh=-14:bh=14:enable='between(t,", text)
        self.assertIn("all_opacity=0.0000:enable='between(t,", text)
        self.assertNotIn("between(t,0.0000,10", text)


class SegmentTests(unittest.TestCase):
    def _settings(self, project, preset="project"):
        from cuvio.engines import export_presets as ep

        return ep.build_export_settings(project, ep.ExportChoice(preset=preset), ENCODERS)

    def test_cuts_avoid_titles_and_fall_on_exact_frames(self) -> None:
        from cuvio.engines.segment_export import plan_segments

        project = _project(seconds=12)
        project.timeline.title_clips.append(TitleClip(
            id="t", text="Salut", timeline_start_us=5 * S, duration_us=2 * S))
        segments = plan_segments(project, self._settings(project), 2)
        self.assertEqual(len(segments), 2)
        cut = segments[0][1]
        self.assertFalse(5 * S - 40_000 < cut < 7 * S + 40_000)
        self.assertEqual((cut * 30) % S, 0)        # image exacte en µs
        self.assertEqual(segments[0][0], 0)
        self.assertEqual(segments[-1][1], 12 * S)

    def test_no_segments_when_unsafe(self) -> None:
        from cuvio.core.models import TimelineTransition
        from cuvio.engines.segment_export import plan_segments

        project = _project(seconds=3)       # V0.16.2 : morceaux de 2 s au moins (originaux lourds)
        self.assertIsNone(plan_segments(project, self._settings(project), 2))   # trop court
        project = _project(seconds=12)
        self.assertIsNone(plan_segments(project, self._settings(project), 1))
        self.assertIsNone(plan_segments(project, self._settings(project, "gif"), 2))

    def test_cut_clip_continues_in_its_source(self) -> None:
        from cuvio.engines.segment_export import segment_project

        project = _project(seconds=10)
        clip = project.timeline.clips[0]
        _zoom(clip)
        clip.video_fade_out_us = 500_000
        part = segment_project(project, 2 * S, 6 * S)
        piece = part.timeline.clips[0]
        self.assertEqual((piece.timeline_start_us, piece.source_in_us, piece.source_out_us),
                         (0, 2 * S, 6 * S))
        self.assertEqual(piece.video_fade_out_us, 0)   # le fondu est dans un autre morceau
        self.assertAlmostEqual(piece.property_value_at("scale_percent", 0),
                               clip.property_value_at("scale_percent", 2 * S), places=3)
        last = segment_project(project, 6 * S, 10 * S).timeline.clips[0]
        self.assertEqual(last.video_fade_out_us, 500_000)

    def test_parallel_export_glues_parts_and_sound(self) -> None:
        from cuvio.engines.export_engine import ExportEngine

        project = _project(seconds=12)
        engine = ExportEngine()
        engine.parallel_segments = True
        settings = self._settings(project)
        seen = {}

        def fake_parallel(feed, *args, **kwargs):
            # V0.16.2 : les morceaux arrivent pendant que les premiers s'encodent.
            import time as _time
            while not feed.closed:
                _time.sleep(0.01)
            seen["jobs"] = [(job.command, job.path, job.length_us) for job in feed.jobs]
            for job in feed.jobs:
                Path(job.path).write_bytes(b"x")

        def fake_stage(command, output, *args, **kwargs):
            seen["mux"] = command
            Path(output).write_bytes(b"film")

        with mock.patch.dict(os.environ, {"CUVIO_EXPORT_MORCEAUX": "2"}), \
                mock.patch.object(engine, "_run_job_feed", side_effect=fake_parallel), \
                mock.patch.object(engine, "_run_stage", side_effect=fake_stage), \
                mock.patch.object(engine, "_title_descriptors", return_value=[]):
            import tempfile
            with tempfile.TemporaryDirectory() as folder:
                out = Path(folder) / "film.mp4"
                engine._export_staged(project, out, None, None, settings)  # noqa: SLF001
        jobs = seen["jobs"]
        self.assertEqual(len(jobs), 3)                     # le son + 2 morceaux
        self.assertIn("-vn", jobs[0][0])                   # V0.15.1 : le son d'abord
        self.assertIn("-frames:v", jobs[1][0])
        self.assertIn("-an", jobs[1][0])
        self.assertEqual(sum(length for _c, _p, length in jobs), 12 * S)
        self.assertIn("concat", seen["mux"])
        self.assertEqual(engine._force_animated_scale, frozenset())  # noqa: SLF001

    def test_queue_engine_uses_parts(self) -> None:
        import inspect

        from cuvio.ui import main_window

        self.assertIn("engine.parallel_segments = True", inspect.getsource(main_window))


if __name__ == "__main__":
    unittest.main()
