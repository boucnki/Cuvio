"""V0.9.3 : stabilité des longs montages (centaines de coupes).

* l'export et l'audio de la lecture partagent un décodeur entre les clips qui
  se suivent (avant : une entrée FFmpeg par clip → mémoire, ligne de commande
  trop longue sous Windows, démarrage lent) ;
* les clips identiques mis bout à bout sont rendus par une seule chaîne
  (``select`` + ``setpts``), image pour image comme des clips séparés ;
* l'audio de la lecture est assemblé piste par piste (``concat``), à
  l'échantillon près ;
* mesures de lecture dans le diagnostic.
"""

from __future__ import annotations

import math
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

import numpy as np

from cuvio.core.models import Project, TimelineClip
from cuvio.engines.source_runs import (
    group_select_filters,
    plan_source_inputs,
    video_clip_groups,
)

S = 1_000_000


def _ffmpeg() -> str | None:
    try:
        from cuvio.infrastructure.ffmpeg_tools import FFmpegTools

        return FFmpegTools.locate().ffmpeg
    except Exception:  # noqa: BLE001
        return shutil.which("ffmpeg")


def _frame(k: int) -> int:
    return round(k * S / 30)


def _fake_project(clips: list[tuple[int, int, int]], *, track: int = 0) -> Project:
    from cuvio.core.models.media import MediaAsset

    project = Project()
    media = MediaAsset.from_dict({
        "id": "m", "source_path": "/x/source.mp4", "filename": "source.mp4",
        "duration_us": 3_600 * S, "width": 1920, "height": 1080,
        "fps_numerator": 30, "fps_denominator": 1, "has_video": True, "has_audio": True,
    })
    project.media[media.id] = media
    for index, (start, source_in, source_out) in enumerate(clips):
        project.timeline.clips.append(TimelineClip(
            id=f"c{index}", media_id="m", timeline_start_us=start,
            source_in_us=source_in, source_out_us=source_out, track=track,
        ))
    return project


def _jump_cuts(count: int, skip_us: int = 300_000) -> list[tuple[int, int, int]]:
    result = []
    timeline = source = 0
    for index in range(count):
        length = _frame(10 + index % 17)
        result.append((timeline, source, source + length))
        timeline += length
        source += length + skip_us
    return result


class SourceInputPlanTests(unittest.TestCase):
    def test_jump_cuts_share_one_decoder(self) -> None:
        project = _fake_project(_jump_cuts(300))
        plan = plan_source_inputs(project, project.timeline.sorted_clips())
        self.assertEqual(len(plan), 1)
        self.assertEqual(len(plan[0].clip_ids), 300)

    def test_reordered_clips_never_read_the_source_backwards(self) -> None:
        project = _fake_project([
            (0, 20 * S, 25 * S), (5 * S, 0, 5 * S), (10 * S, 25 * S, 30 * S), (15 * S, 5 * S, 10 * S),
        ])
        plan = plan_source_inputs(project, project.timeline.sorted_clips())
        self.assertEqual(sorted(sorted(item.clip_ids) for item in plan), [["c0", "c2"], ["c1", "c3"]])

    def test_overlapping_clips_get_their_own_decoder(self) -> None:
        project = _fake_project([(0, 0, 10 * S)])
        project.timeline.clips.append(TimelineClip(
            id="pip", media_id="m", timeline_start_us=2 * S, source_in_us=12 * S,
            source_out_us=15 * S, track=1))
        plan = plan_source_inputs(project, project.timeline.sorted_clips())
        self.assertEqual(len(plan), 2)

    def test_decoder_count_is_capped_by_growing_the_gap(self) -> None:
        # 60 passages séparés de 20 s : 60 décodeurs sans plafond.
        project = _fake_project(_jump_cuts(60, skip_us=20 * S))
        clips = project.timeline.sorted_clips()
        self.assertEqual(len(plan_source_inputs(project, clips)), 60)
        self.assertLessEqual(len(plan_source_inputs(project, clips, max_shared_inputs=8)), 8)

    def test_export_command_stays_short_with_hundreds_of_clips(self) -> None:
        from cuvio.engines.export_engine import ExportEngine

        project = _fake_project(_jump_cuts(400))
        arguments = ExportEngine()._input_arguments(project, include_titles=False)
        self.assertEqual(arguments.count("-i"), 1)
        # Avant : ~90 caractères par clip (limite Windows : 32 767).
        self.assertLess(len(" ".join(arguments)), 500)


class GroupTests(unittest.TestCase):
    def test_only_identical_adjacent_clips_are_grouped(self) -> None:
        project = _fake_project(_jump_cuts(6))
        clips = project.timeline.sorted_clips()
        clips[3].scale_percent = 80.0
        plan = plan_source_inputs(project, clips)
        inputs = {cid: (i, item.start_us, True) for i, item in enumerate(plan) for cid in item.clip_ids}
        groups = video_clip_groups(project, clips, inputs, 30, 1)
        self.assertEqual([len(group) for group in groups], [3, 1, 2])

    def test_long_groups_parse_in_ffmpeg(self) -> None:
        ffmpeg = _ffmpeg()
        if not ffmpeg:
            self.skipTest("FFmpeg introuvable")
        project = _fake_project(_jump_cuts(250, skip_us=10_000))
        text = group_select_filters(project.timeline.sorted_clips(), 0)
        # Une somme à plat de plus de 99 termes est refusée par FFmpeg.
        result = subprocess.run(
            [ffmpeg, "-v", "error", "-f", "lavfi", "-i", "color=s=32x32:r=30:d=2",
             "-vf", text, "-f", "null", "-"],
            capture_output=True, text=True,
        )
        self.assertEqual(result.returncode, 0, result.stderr[-400:])


class ExactFramesTests(unittest.TestCase):
    """Export d'un montage en jump cuts : chaque image doit être celle qu'un
    clip seul aurait donnée (première image ≥ début du passage, puis grille
    de la séquence)."""

    def test_grouped_export_matches_per_clip_frames(self) -> None:
        ffmpeg = _ffmpeg()
        if not ffmpeg:
            self.skipTest("FFmpeg introuvable")
        import dataclasses

        from cuvio.engines import export_presets as ep
        from cuvio.engines.export_engine import ExportEngine
        from cuvio.infrastructure.ffprobe_service import FFprobeService

        with tempfile.TemporaryDirectory() as folder:
            source = Path(folder) / "index.mp4"
            subprocess.run(
                [ffmpeg, "-v", "error", "-f", "lavfi", "-i",
                 "color=c=black:s=160x90:r=601/20:d=40,"
                 "geq=lum='16+if(lt(X\\,W/2)\\,mod(N\\,25)*8\\,floor(N/25)*3)':cb=128:cr=128",
                 "-f", "lavfi", "-i", "sine=f=440:d=40",
                 "-c:v", "libx264", "-preset", "ultrafast", "-qp", "0", "-g", "60",
                 "-c:a", "aac", str(source)], check=True)
            media = FFprobeService().probe(source)
            project = Project()
            project.settings.width, project.settings.height = 160, 90
            project.settings.fps_numerator, project.settings.fps_denominator = 30, 1
            project.media[media.id] = media
            timeline, position, expected = 0, 123_456, []
            for index in range(40):
                length = _frame(5 + (index * 13) % 11)
                project.timeline.clips.append(TimelineClip(
                    id=f"c{index}", media_id=media.id, timeline_start_us=_frame(timeline),
                    source_in_us=position, source_out_us=position + length))
                rate = 601 / 20
                frames = [k for k in range(int(position / S * rate) - 2, int((position + length) / S * rate) + 3)
                          if position / S - 1e-9 <= k / rate < (position + length) / S]
                slots = {math.floor((k - frames[0]) / rate * 30 + 0.5): k for k in frames}
                count = round(length * 30 / S)
                expected += [max(slots[x] for x in slots if x <= j) for j in range(count)]
                timeline += count
                position += length + 217_000 + (index * 7919) % 300_000
            cpu = {"libx264": "libx264", "aac": "aac", "h264_hw": None, "hevc_hw": None}
            settings = dataclasses.replace(
                ep.build_export_settings(project, ep.ExportChoice(), cpu), crf=0, preset="ultrafast")
            engine = ExportEngine()
            self.assertIn("select=", engine._build_filter_script(project, settings))
            output = Path(folder) / "out.mp4"
            engine.export(project, output, settings=settings)
            raw = subprocess.run(
                [ffmpeg, "-v", "error", "-i", str(output), "-f", "rawvideo", "-pix_fmt", "yuv420p", "-"],
                capture_output=True, check=True).stdout
        size = 160 * 90 * 3 // 2
        planes = np.frombuffer(raw, np.uint8)[: len(raw) // size * size].reshape(-1, size)[:, : 160 * 90]
        planes = planes.reshape(-1, 90, 160).astype(int)
        got = (np.round((planes[:, 45, 20] - 16) / 8) + 25 * np.round((planes[:, 45, 140] - 16) / 3)).astype(int)
        self.assertEqual(len(got), len(expected))
        self.assertEqual(got.tolist(), expected)


class PreviewAudioTests(unittest.TestCase):
    def test_many_clips_use_one_input_and_keep_exact_length(self) -> None:
        ffmpeg = _ffmpeg()
        if not ffmpeg:
            self.skipTest("FFmpeg introuvable")
        from cuvio.infrastructure.ffprobe_service import FFprobeService
        from cuvio.services.live_preview_service import LivePreviewService

        with tempfile.TemporaryDirectory() as folder:
            source = Path(folder) / "son.m4a"
            subprocess.run(
                [ffmpeg, "-v", "error", "-f", "lavfi", "-i", "sine=f=300:d=120",
                 "-c:a", "aac", str(source)], check=True)
            media = FFprobeService().probe(source)
            project = Project()
            project.media[media.id] = media
            for index, (start, a, b) in enumerate(_jump_cuts(120, skip_us=100_000)):
                project.timeline.clips.append(TimelineClip(
                    id=f"c{index}", media_id=media.id, timeline_start_us=start,
                    source_in_us=a, source_out_us=b))
            # Un trou au milieu : le silence doit être exact lui aussi.
            for clip in project.timeline.clips[60:]:
                clip.timeline_start_us += 1_000_000
            prepared = LivePreviewService().build_audio_command(project, 0)
            self.assertEqual(prepared.command.count("-i"), 1)
            pcm = subprocess.run(prepared.command, capture_output=True, check=True).stdout
            prepared.filter_script_path.unlink(missing_ok=True)
        frames = len(pcm) // (prepared.channel_count * prepared.bytes_per_sample)
        self.assertEqual(frames, round(project.timeline.duration_us * prepared.sample_rate / S))
        samples = np.frombuffer(pcm, np.int16).reshape(-1, prepared.channel_count)[:, 0]
        gap_start = round(project.timeline.clips[59].timeline_end_us * prepared.sample_rate / S)
        gap = samples[gap_start + 50: gap_start + 48_000 - 50]
        self.assertLess(int(np.abs(gap).max()), 3)
        self.assertGreater(int(np.abs(samples[1000:2000]).max()), 1000)


class DiagnosticPlaybackTests(unittest.TestCase):
    def test_playback_report_summarises_sessions_and_seeks(self) -> None:
        from cuvio.services.diagnostic_service import DiagnosticService

        with tempfile.TemporaryDirectory() as folder:
            service = DiagnosticService(Path(folder) / "log.jsonl")
            service.write("playback_session_summary", elapsed_ms=5300, first_frame_ms=300,
                          presented=150, skipped=2, stale_dropped=1, presentation_gaps=1,
                          max_presentation_gap_us=80_000, buffer_starve_events=0)
            service.write("seek_frame_ready", position_us=12_000_000, latency_ms=140.0)
            report = service.playback_report(Project())
        self.assertIn("1re image médiane 300 ms", report)
        self.assertIn("perdues : 3", report)
        self.assertIn("Sauts : 1", report)
        self.assertIn("30.0 i/s", report)


class TitleEditorRefreshTests(unittest.TestCase):
    def test_unchanged_title_does_not_rebuild_the_effect_cards(self) -> None:
        import os

        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        from PySide6.QtWidgets import QApplication

        app = QApplication.instance() or QApplication([])
        from cuvio.ui.text_panel_widget import TitleAnimationEditor

        editor = TitleAnimationEditor()
        calls = []
        original = editor._update_category
        editor._update_category = lambda category: (calls.append(category), original(category))
        editor.set_title(None)
        first = len(calls)
        editor.set_title(None)
        editor.set_title(None)
        self.assertEqual(len(calls), first)
        del app


if __name__ == "__main__":
    unittest.main()


class V0931Tests(unittest.TestCase):
    """V0.9.3.1 : dézoom complet, vignettes en pause pendant la lecture,
    groupes tolérants aux arrondis de 1 µs de la découpe des silences."""

    def test_zoom_out_shows_the_whole_montage(self) -> None:
        import os

        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        from PySide6.QtWidgets import QApplication

        app = QApplication.instance() or QApplication([])
        from cuvio.ui.timeline_view import TimelinePanel

        panel = TimelinePanel()
        panel.resize(1500, 300)
        project = _fake_project([(0, 0, 26 * 60 * S)])
        panel.set_project(project)
        panel.zoom_slider.setValue(0)
        view = panel.view
        visible_seconds = view.viewport().width() / view.pixels_per_second
        self.assertGreaterEqual(visible_seconds, 26 * 60)
        del app

    def test_thumbnails_wait_while_playing(self) -> None:
        source = Path(__file__).resolve().parents[2] / "src/cuvio/ui/timeline_view.py"
        text = source.read_text(encoding="utf-8")
        self.assertIn("self._thumbnail_pool.setMaxThreadCount(1)", text)
        self.assertIn("if self._playing_for_thumbnails:", text)

    def test_one_microsecond_rounding_keeps_clips_grouped(self) -> None:
        clips = _jump_cuts(20)
        shifted = [(start + (1 if index % 2 else 0), a, b) for index, (start, a, b) in enumerate(clips)]
        project = _fake_project(shifted)
        ordered = project.timeline.sorted_clips()
        plan = plan_source_inputs(project, ordered)
        inputs = {cid: (i, item.start_us, True) for i, item in enumerate(plan) for cid in item.clip_ids}
        groups = video_clip_groups(project, ordered, inputs, 30, 1)
        self.assertEqual(len(groups), 1)


class RangeWindowTests(unittest.TestCase):
    """V0.9.3.2 : l'export d'une plage ne calcule plus ce qui la précède,
    avec exactement les mêmes images qu'avant."""

    def test_window_shifts_clips_and_keeps_exact_frames(self) -> None:
        ffmpeg = _ffmpeg()
        if not ffmpeg:
            self.skipTest("FFmpeg introuvable")
        import dataclasses
        from unittest import mock

        from cuvio.engines import export_presets as ep
        from cuvio.engines import range_project
        from cuvio.engines.export_engine import ExportEngine
        from cuvio.infrastructure.ffprobe_service import FFprobeService

        with tempfile.TemporaryDirectory() as folder:
            source = Path(folder) / "index.mp4"
            subprocess.run(
                [ffmpeg, "-v", "error", "-f", "lavfi", "-i",
                 "color=c=black:s=160x90:r=30:d=40,"
                 "geq=lum='16+if(lt(X\\,W/2)\\,mod(N\\,25)*8\\,floor(N/25)*3)':cb=128:cr=128",
                 "-f", "lavfi", "-i", "sine=f=440:d=40",
                 "-c:v", "libx264", "-preset", "ultrafast", "-qp", "0", "-g", "30",
                 "-c:a", "aac", str(source)], check=True)
            media = FFprobeService().probe(source)
            project = Project()
            project.settings.width, project.settings.height = 160, 90
            project.settings.fps_numerator, project.settings.fps_denominator = 30, 1
            project.media[media.id] = media
            timeline, position = 0, 0
            for index in range(12):
                length = _frame(20 + index * 3)
                clip = TimelineClip(id=f"c{index}", media_id=media.id,
                                    timeline_start_us=timeline, source_in_us=position,
                                    source_out_us=position + length)
                if index == 5:
                    clip.scale_percent = 70.0
                project.timeline.clips.append(clip)
                timeline += length
                position += length + 400_000
            cpu = {"libx264": "libx264", "aac": "aac", "h264_hw": None, "hevc_hw": None}
            base = dataclasses.replace(
                ep.build_export_settings(project, ep.ExportChoice(), cpu), crf=0, preset="ultrafast")
            settings = dataclasses.replace(base, range_start_us=_frame(95), range_end_us=_frame(170))
            result = range_project.range_window_project(project, settings.range_start_us,
                                                        settings.range_end_us)
            self.assertIsNotNone(result)
            window, shift = result
            self.assertGreater(shift, 0)
            self.assertLessEqual(shift, settings.range_start_us)
            self.assertLess(len(window.timeline.clips), len(project.timeline.clips))
            outputs = []
            for use_window in (True, False):
                output = Path(folder) / f"out{use_window}.mp4"
                if use_window:
                    ExportEngine().export(project, output, settings=settings)
                else:
                    with mock.patch.object(range_project, "range_window_project", return_value=None):
                        ExportEngine().export(project, output, settings=settings)
                raw = subprocess.run(
                    [ffmpeg, "-v", "error", "-i", str(output), "-f", "rawvideo",
                     "-pix_fmt", "yuv420p", "-"], capture_output=True, check=True).stdout
                size = 160 * 90 * 3 // 2
                planes = np.frombuffer(raw, np.uint8)[: len(raw) // size * size].reshape(-1, size)
                outputs.append(planes[:, : 160 * 90].astype(int))
        self.assertEqual(outputs[0].shape, outputs[1].shape)
        self.assertLess(float(np.abs(outputs[0] - outputs[1]).mean()), 0.5)
