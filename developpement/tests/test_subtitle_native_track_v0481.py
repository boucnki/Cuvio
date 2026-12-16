"""V0.4.8.1 — piste graphique native de sous-titres."""
from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from cuvio.core.models import Project, SubtitleCue
from cuvio.engines.export_engine import ExportEngine, ExportSettings
from cuvio.engines.render_plan import TitleLayerInput, append_title_track_layers
from cuvio.engines.subtitle_render import (
    active_subtitle_titles,
    nearby_subtitle_titles,
    renderable_subtitle_titles,
)
from cuvio.infrastructure.ffmpeg_tools import FFmpegTools
from cuvio.services.title_texture_cache import RenderedTitleTexture, TitleTextureCache
from cuvio.services.subtitle_track_cache import SubtitleTrackVideoCache


class _NativeProbeRenderer:
    identity = "directwrite-probe-v0481"

    def __init__(self) -> None:
        self.calls = 0

    def render(self, title, settings) -> RenderedTitleTexture:
        del title, settings
        self.calls += 1
        return RenderedTitleTexture(
            2,
            2,
            bytes((255, 255, 255, 255)) * 4,
            self.identity,
        )


def _settings(project: Project) -> ExportSettings:
    return ExportSettings(
        key="subtitle-native-test",
        label="Sous-titres natifs",
        description="",
        width=project.settings.width,
        height=project.settings.height,
        fps_numerator=project.settings.fps_numerator,
        fps_denominator=project.settings.fps_denominator,
        audio_sample_rate=project.settings.audio_sample_rate,
        preset="ultrafast",
    )


def _project(*, burn_in: bool = True) -> Project:
    project = Project()
    project.subtitle_track.burn_in = burn_in
    project.subtitles = [
        SubtitleCue(1_000_000, 3_000_000, "Un sous-titre blanc")
    ]
    return project


class SubtitleNativeLayerTests(unittest.TestCase):
    def test_legacy_default_remains_visually_unchanged(self) -> None:
        project = _project(burn_in=False)
        self.assertEqual(renderable_subtitle_titles(project), ())
        self.assertEqual(project.timeline.title_clips, [])

    def test_cue_is_an_ephemeral_clean_title_layer(self) -> None:
        project = _project()
        layer, = renderable_subtitle_titles(project)
        self.assertTrue(layer.id.startswith("subtitle:"))
        self.assertEqual(layer.text, "Un sous-titre blanc")
        self.assertEqual(layer.timeline_start_us, 1_000_000)
        self.assertEqual(layer.duration_us, 2_000_000)
        self.assertEqual(layer.style.fill_rgba, (1.0, 1.0, 1.0, 1.0))
        self.assertAlmostEqual(layer.style.font_size_px, 64.0)
        self.assertAlmostEqual(layer.position_y, 324.0)
        self.assertEqual(project.timeline.title_clips, [])
        self.assertNotIn(layer.id, str(project.to_dict()))

    def test_active_and_warmup_windows_are_bounded(self) -> None:
        project = _project()
        project.subtitles.extend([
            SubtitleCue(4_000_000, 5_000_000, "Deux"),
            SubtitleCue(6_000_000, 7_000_000, "Trois"),
        ])
        self.assertEqual(len(active_subtitle_titles(project, 2_000_000)), 1)
        nearby = nearby_subtitle_titles(project, 0)
        self.assertEqual([layer.text for layer in nearby], ["Un sous-titre blanc", "Deux"])

    def test_export_uses_shared_texture_and_canonical_title_graph(self) -> None:
        project = _project()
        renderer = _NativeProbeRenderer()
        with tempfile.TemporaryDirectory() as directory:
            cache = TitleTextureCache(directory, renderer)
            engine = ExportEngine(FFmpegTools("ffmpeg", "ffprobe"), cache)
            layer, = renderable_subtitle_titles(project)
            descriptor = cache.descriptor(layer, project.settings)
            graph: list[str] = []
            current, count = append_title_track_layers(
                graph,
                "base",
                project,
                track=None,
                output_width=project.settings.width,
                output_height=project.settings.height,
                fps="25/1",
                title_inputs={
                    layer.id: TitleLayerInput(
                        0,
                        descriptor.width,
                        descriptor.height,
                        descriptor.raster_scale,
                    )
                },
                namespace="subtitles_",
                title_layers=(layer,),
            )
            self.assertEqual(current, "subtitles_title0mix")
            self.assertEqual(count, 1)
            joined = ";\n".join(graph)
            self.assertIn("subtitles_title0", joined)
            self.assertIn("gte(t,1.000000)*lt(t,3.000000)", joined)

            # The export descriptor asks the same content-addressed cache for
            # the same layer, therefore DirectWrite rasterizes it only once.
            export_descriptor, = engine._subtitle_descriptors(project)
            self.assertEqual(export_descriptor[1], descriptor)
            self.assertEqual(renderer.calls, 1)

    def test_audio_only_graph_never_rasterizes_subtitles(self) -> None:
        project = _project()
        renderer = _NativeProbeRenderer()
        with tempfile.TemporaryDirectory() as directory:
            cache = TitleTextureCache(directory, renderer)
            engine = ExportEngine(FFmpegTools("ffmpeg", "ffprobe"), cache)
            engine._build_audio_filter_script(project, _settings(project))
            self.assertEqual(renderer.calls, 0)

    def test_prerendered_track_is_one_export_input_for_all_cues(self) -> None:
        project = _project()
        project.subtitles.extend(
            SubtitleCue(index * 1_000_000, (index + 1) * 1_000_000, f"Cue {index}")
            for index in range(2, 102)
        )
        renderer = _NativeProbeRenderer()
        with tempfile.TemporaryDirectory() as directory:
            cache = TitleTextureCache(directory, renderer)
            engine = ExportEngine(FFmpegTools("ffmpeg", "ffprobe"), cache)
            track = Path(directory) / "one-transparent-track.mov"
            engine._subtitle_track_video = track
            arguments = engine._input_arguments(project)
            self.assertEqual(arguments.count(str(track)), 1)
            self.assertEqual(renderer.calls, 0)

            graph = engine._build_filter_script(project, _settings(project))
            self.assertIn("subtitles_tracksrc", graph)
            self.assertIn("subtitles_trackmix", graph)
            self.assertNotIn("subtitles_title0", graph)
            self.assertEqual(renderer.calls, 0)

    def test_track_cache_key_changes_with_text_timing_and_style(self) -> None:
        project = _project()
        renderer = _NativeProbeRenderer()
        with tempfile.TemporaryDirectory() as directory:
            texture_cache = TitleTextureCache(directory, renderer)
            track_cache = SubtitleTrackVideoCache(Path(directory) / "tracks")
            initial = track_cache.key_for(project, texture_cache)
            project.subtitles[0].text = "Texte corrigé"
            changed_text = track_cache.key_for(project, texture_cache)
            self.assertNotEqual(initial, changed_text)
            project.subtitle_track.style.font_size_px = 72.0
            changed_style = track_cache.key_for(project, texture_cache)
            self.assertNotEqual(changed_text, changed_style)


if __name__ == "__main__":
    unittest.main()
