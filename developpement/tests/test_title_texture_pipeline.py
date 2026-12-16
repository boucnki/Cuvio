from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

from cuvio.core.models import Project
from cuvio.engines.export_engine import ExportEngine, ExportSettings
from cuvio.engines.render_plan import (
    TitleLayerInput,
    append_title_track_layers,
    title_scale_safety_factor,
)
from cuvio.engines.timeline_engine import TimelineEngine
from cuvio.infrastructure.ffmpeg_tools import FFmpegTools
from cuvio.services.live_preview_service import LivePreviewService
from cuvio.services.title_texture_cache import (
    RenderedTitleTexture,
    ResilientTitleTextureRenderer,
    TitleTextureError,
    TitleTextureCache,
)


class _WhiteRenderer:
    identity = "test-white-renderer-v1"

    def __init__(self) -> None:
        self.calls = 0

    def render(self, title, settings) -> RenderedTitleTexture:
        self.calls += 1
        # BGRA premultiplied: one transparent and one opaque white pixel.
        return RenderedTitleTexture(
            2,
            1,
            bytes((0, 0, 0, 0, 255, 255, 255, 255)),
            "test",
            max(1.0, min(4.0, float(title.scale_percent) / 100.0)),
        )


class _FailingRenderer:
    identity = "failing-native"

    def __init__(self) -> None:
        self.calls = 0

    def render(self, title, settings) -> RenderedTitleTexture:
        del title, settings
        self.calls += 1
        raise TitleTextureError("GPU indisponible")


def _settings(project: Project) -> ExportSettings:
    return ExportSettings(
        key="parity",
        label="Parity",
        description="",
        width=project.settings.width,
        height=project.settings.height,
        fps_numerator=project.settings.fps_numerator,
        fps_denominator=project.settings.fps_denominator,
        audio_sample_rate=project.settings.audio_sample_rate,
        preset="ultrafast",
    )


class TitleTexturePipelineTests(unittest.TestCase):
    def _project(self) -> Project:
        project = Project()
        TimelineEngine(project.timeline).insert_title(
            "Titre blanc",
            timeline_start_us=0,
            duration_us=2_000_000,
        )
        return project

    def test_cache_is_content_addressed_and_reuses_the_png(self) -> None:
        renderer = _WhiteRenderer()
        with tempfile.TemporaryDirectory() as directory:
            cache = TitleTextureCache(directory, renderer)
            project = self._project()
            title = project.timeline.title_clips[0]
            first = cache.descriptor(title, project.settings)
            second = cache.descriptor(title, project.settings)
            self.assertEqual(first, second)
            self.assertEqual(renderer.calls, 1)
            self.assertEqual(first.path.read_bytes()[:8], b"\x89PNG\r\n\x1a\n")

    def test_preview_and_export_use_the_exact_same_title_subgraph(self) -> None:
        renderer = _WhiteRenderer()
        with tempfile.TemporaryDirectory() as directory:
            cache = TitleTextureCache(directory, renderer)
            project = self._project()
            tools = FFmpegTools("ffmpeg", "ffprobe")
            settings = _settings(project)
            export = ExportEngine(tools, cache)
            preview = LivePreviewService(tools, cache)

            export_graph = export._build_filter_script(project, settings)
            descriptor = cache.descriptor(project.timeline.title_clips[0], project.settings)
            preview_graph = preview._build_video_filter_script(
                project,
                settings,
                title_input_map={
                    project.timeline.title_clips[0].id: TitleLayerInput(
                        0,
                        descriptor.width,
                        descriptor.height,
                        descriptor.raster_scale,
                    )
                },
            )

            export_title_lines = [
                line for line in export_graph.split(";\n")
                if "titles_" in line and ("trim=end_frame=1" in line or "overlay=" in line)
            ]
            # V0.4.7.4: the live preview blends in packed RGB (its output is
            # RGBA) while H.264 export keeps YUV overlays.  Everything else in
            # the title subgraph must stay byte-identical.
            preview_title_lines = [
                line.replace("overlay=format=rgb:", "overlay=")
                for line in preview_graph.split(";\n")
                if "titles_" in line and ("trim=end_frame=1" in line or "overlay=" in line)
            ]
            self.assertEqual(export_title_lines, preview_title_lines)
            self.assertEqual(len(export_title_lines), 2)
            self.assertEqual(renderer.calls, 1)

    def test_project_round_trip_keeps_native_title_fields(self) -> None:
        project = self._project()
        restored = Project.from_dict(project.to_dict())
        self.assertEqual(restored.timeline.title_clips[0].to_dict(), project.timeline.title_clips[0].to_dict())
        self.assertIn("native_titles", project.to_dict()["required_features"])

    def test_live_slice_keeps_an_active_title_without_name_error(self) -> None:
        project = self._project()
        service = LivePreviewService(FFmpegTools("ffmpeg", "ffprobe"))
        sliced = service.slice_project(project, 250_000, 1_250_000)
        self.assertEqual(len(sliced.timeline.title_clips), 1)
        self.assertEqual(sliced.timeline.title_clips[0].timeline_start_us, 0)
        self.assertEqual(sliced.timeline.title_clips[0].duration_us, 1_000_000)

    def test_enlarged_title_uses_supersampling_and_a_bounded_filter_surface(self) -> None:
        renderer = _WhiteRenderer()
        with tempfile.TemporaryDirectory() as directory:
            cache = TitleTextureCache(directory, renderer)
            project = self._project()
            title = project.timeline.title_clips[0]
            original_key = cache.key_for(title, project.settings)
            title.scale_percent = 300.0
            enlarged_key = cache.key_for(title, project.settings)
            self.assertNotEqual(original_key, enlarged_key)

            descriptor = cache.descriptor(title, project.settings)
            self.assertGreater(descriptor.raster_scale, 1.0)
            graph: list[str] = []
            current, count = append_title_track_layers(
                graph,
                "base",
                project,
                track=None,
                output_width=1920,
                output_height=1080,
                fps="25/1",
                title_inputs={
                    title.id: TitleLayerInput(
                        0,
                        descriptor.width,
                        descriptor.height,
                        descriptor.raster_scale,
                    )
                },
                namespace="titles_",
            )
            self.assertEqual(count, 1)
            self.assertEqual(current, "titles_title0mix")
            expected_safety = title_scale_safety_factor(
                descriptor.width,
                descriptor.height,
                title.scale_percent / 100.0 / descriptor.raster_scale,
                title.scale_percent / 100.0 / descriptor.raster_scale,
            )
            self.assertIn(f"*{expected_safety:.9f}/2", graph[0])
            self.assertNotIn("sqrt(16000000", graph[0])

    def test_runtime_native_failure_switches_to_fallback(self) -> None:
        primary = _FailingRenderer()
        fallback = _WhiteRenderer()
        renderer = ResilientTitleTextureRenderer(primary, fallback)
        project = self._project()
        title = project.timeline.title_clips[0]
        first = renderer.render(title, project.settings)
        second = renderer.render(title, project.settings)
        self.assertEqual(first.backend, "test")
        self.assertEqual(second.backend, "test")
        self.assertEqual(primary.calls, 1)
        self.assertEqual(fallback.calls, 2)

    def test_audio_only_arguments_do_not_materialise_titles(self) -> None:
        renderer = _WhiteRenderer()
        with tempfile.TemporaryDirectory() as directory:
            cache = TitleTextureCache(directory, renderer)
            project = self._project()
            export = ExportEngine(FFmpegTools("ffmpeg", "ffprobe"), cache)
            export._input_arguments(project, include_titles=False)
            self.assertEqual(renderer.calls, 0)

    def test_invalid_atlas_metadata_is_ignored_and_regenerated(self) -> None:
        renderer = _WhiteRenderer()
        with tempfile.TemporaryDirectory() as directory:
            cache = TitleTextureCache(directory, renderer)
            project = self._project()
            title = project.timeline.title_clips[0]
            first = cache.descriptor(title, project.settings)
            metadata_path = first.path.with_suffix(".json")
            metadata = json.loads(metadata_path.read_text(encoding="utf-8"))
            metadata["frame_count"] = 999_999
            metadata_path.write_text(json.dumps(metadata), encoding="utf-8")

            fresh_cache = TitleTextureCache(directory, renderer)
            regenerated = fresh_cache.descriptor(title, project.settings)
            self.assertEqual(regenerated.frame_count, 1)
            self.assertEqual(renderer.calls, 2)

    def test_truncated_cached_png_is_regenerated_before_export(self) -> None:
        renderer = _WhiteRenderer()
        with tempfile.TemporaryDirectory() as directory:
            cache = TitleTextureCache(directory, renderer)
            project = self._project()
            title = project.timeline.title_clips[0]
            first = cache.descriptor(title, project.settings)
            first.path.write_bytes(b"not a png")

            fresh_cache = TitleTextureCache(directory, renderer)
            regenerated = fresh_cache.descriptor(title, project.settings)
            self.assertEqual(
                regenerated.path.read_bytes()[:8], b"\x89PNG\r\n\x1a\n"
            )
            self.assertEqual(renderer.calls, 2)


if __name__ == "__main__":
    unittest.main()
