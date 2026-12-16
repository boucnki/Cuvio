"""N'importe quel PC (V0.11.3) : profil matériel et voies carte par marque."""

from __future__ import annotations

import os
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from cuvio.core.models import MediaAsset, Project, TimelineClip
from cuvio.services import hardware_profile as hp
from cuvio.services.hardware_profile import (
    HardwareProfile,
    fit_size,
    hwaccel_arguments,
    scale_chain,
    set_profile_for_tests,
)

S = 1_000_000


def _profile(backend: str | None, encoder: str | None = None) -> HardwareProfile:
    return HardwareProfile(
        key="test", gpus=["Carte de test"], cpu_threads=8, scale_backend=backend,
        scale_template=None, scale_codecs=["h264", "hevc", "h265"],
        h264_encoder=encoder,
    )


def _media(**changes) -> MediaAsset:
    values = dict(id="m", source_path="/tmp/x.mp4", filename="x.mp4", duration_us=10 * S,
                  width=3840, height=2160, fps_numerator=30, video_codec="hevc",
                  color_transfer="bt709", color_primaries="bt709")
    values.update(changes)
    return MediaAsset(**values)


class ChainTests(unittest.TestCase):
    def test_each_vendor_has_its_card_chain(self) -> None:
        self.assertEqual(hwaccel_arguments("cuda")[1], "cuda")
        self.assertEqual(hwaccel_arguments("qsv")[1], "qsv")
        self.assertEqual(hwaccel_arguments("d3d11")[1], "d3d11va")
        self.assertTrue(scale_chain("cuda", 960, 540).startswith("scale_cuda=w=960:h=540"))
        self.assertTrue(scale_chain("qsv", 961, 541).startswith("scale_qsv=w=960:h=540"))
        self.assertTrue(scale_chain("d3d11", 960, 540).startswith("scale_d3d11=width=960"))
        for backend in ("cuda", "qsv", "d3d11"):
            self.assertIn("hwdownload", scale_chain(backend, 64, 64))

    def test_fit_size_never_enlarges(self) -> None:
        self.assertEqual(fit_size(3840, 2160, 960, 540), (960, 540))
        self.assertEqual(fit_size(2160, 3840, 960, 540), (302, 540))
        self.assertEqual(fit_size(640, 360, 960, 540), (640, 360))

    def test_summary_names_the_real_path(self) -> None:
        self.assertIn("Intel", _profile("qsv").summary())
        self.assertIn("processeur", _profile(None).summary())
        self.assertIn("h264_amf", _profile("d3d11", "h264_amf").summary())


@unittest.skipUnless(shutil.which("ffmpeg"), "FFmpeg absent")
class ProbeTests(unittest.TestCase):
    def test_probe_without_card_falls_back_to_processor(self) -> None:
        profile = hp.probe_profile(shutil.which("ffmpeg"), gpus=[])
        self.assertIsNone(profile.scale_backend)  # pas de carte dans le bac à sable
        self.assertEqual(set(profile.details), {"cuda", "qsv", "d3d11"})
        self.assertGreater(profile.cpu_threads, 0)

    def test_profile_is_stored_and_reused(self) -> None:
        with tempfile.TemporaryDirectory() as folder, \
                mock.patch.dict(os.environ, {"LOCALAPPDATA": folder}):
            set_profile_for_tests(None)
            calls = []
            real = hp.probe_profile

            def counting(ffmpeg, *, gpus=None):
                calls.append(1)
                return real(ffmpeg, gpus=gpus)

            with mock.patch.object(hp, "probe_profile", counting):
                hp.current_profile(shutil.which("ffmpeg"))
                set_profile_for_tests(None)  # nouvelle session
                hp.current_profile(shutil.which("ffmpeg"))
            self.assertEqual(len(calls), 1)
            self.assertTrue((Path(folder) / "Cuvio" / "hardware.json").is_file())
        set_profile_for_tests(None)


class PlaybackCommandTests(unittest.TestCase):
    def tearDown(self) -> None:
        set_profile_for_tests(None)

    def _command(self, backend: str):
        from cuvio.services.live_preview_service import LivePreviewService

        set_profile_for_tests(_profile(backend))
        project = Project()
        project.settings.width, project.settings.height = 3840, 2160
        project.settings.fps_numerator, project.settings.fps_denominator = 30, 1
        media = _media()
        project.media[media.id] = media
        project.timeline.clips.append(TimelineClip(
            id="a", media_id=media.id, timeline_start_us=0, source_in_us=0, source_out_us=2 * S))
        service = LivePreviewService()
        if not service.tools.ffmpeg:
            self.skipTest("FFmpeg absent")
        prepared = service.build_video_command(
            project, 0, hardware_decode=True, end_us=S, pixel_format="rgba",
            prepare_package_bridges=False, use_cached_package_bridges=True, gpu_scale=True,
        )
        script = prepared.filter_script_path.read_text(encoding="utf-8")
        prepared.filter_script_path.unlink(missing_ok=True)
        return prepared.command, script

    def test_intel_card_path(self) -> None:
        command, script = self._command("qsv")
        self.assertIn("qsv", command)
        self.assertIn("[0:v:0]scale_qsv=w=960:h=540", script)
        self.assertIn("[gpu0]", script)

    def test_amd_or_any_card_path(self) -> None:
        command, script = self._command("d3d11")
        self.assertIn("d3d11va", command)
        self.assertIn("scale_d3d11=width=960:height=540", script)

    def test_disabled_after_failure_uses_usual_path(self) -> None:
        from cuvio.services.live_preview_service import LivePreviewService

        LivePreviewService.gpu_scale_disabled = True
        try:
            command, script = self._command("cuda")
        finally:
            LivePreviewService.gpu_scale_disabled = False
        self.assertNotIn("-hwaccel_output_format", command)
        self.assertIn("auto", command)
        self.assertNotIn("[gpu0]", script)


class ProxyAndReverseTests(unittest.TestCase):
    def tearDown(self) -> None:
        set_profile_for_tests(None)

    def test_proxy_on_amd_card_uses_card_and_amf(self) -> None:
        from cuvio.services.preview_proxy_service import PreviewProxyService

        set_profile_for_tests(_profile("d3d11", "h264_amf"))
        with tempfile.TemporaryDirectory() as folder:
            service = PreviewProxyService(cache_root=Path(folder))
            if not service.tools.ffmpeg:
                self.skipTest("FFmpeg absent")
            service._encoder_cache[service.tools.ffmpeg] = "h264_amf"  # noqa: SLF001
            prepared = service.build_command(_media(), hardware_decode=True, full_gpu=True)
            command = " ".join(prepared.command)
            self.assertIn("-hwaccel d3d11va", command)
            self.assertIn("scale_d3d11=width=960:height=540", command)
            self.assertIn("h264_amf", command)
            # Les passages (V0.10.6) passent aussi par la carte.
            prepared = service.build_command(
                _media(duration_us=300 * S), hardware_decode=True, full_gpu=True,
                ranges=[(10 * S, 20 * S), (60 * S, 70 * S)],
            )
            command = " ".join(prepared.command)
            self.assertEqual(command.count("-hwaccel d3d11va"), 3)  # + image d'ancrage
            self.assertIn("interleave", command)

    def test_proxy_without_card_path_refuses_gpu_attempt(self) -> None:
        from cuvio.services.preview_proxy_service import PreviewProxyService

        set_profile_for_tests(_profile(None))
        with tempfile.TemporaryDirectory() as folder:
            service = PreviewProxyService(cache_root=Path(folder))
            if not service.tools.ffmpeg:
                self.skipTest("FFmpeg absent")
            with self.assertRaises(RuntimeError):
                service.build_command(_media(), hardware_decode=True, full_gpu=True)
            with self.assertRaises(RuntimeError):  # rotation : jamais par la carte
                set_profile_for_tests(_profile("qsv"))
                service.build_command(_media(rotation=90), hardware_decode=True, full_gpu=True)

    def test_reverse_arguments_for_each_vendor(self) -> None:
        from cuvio.services.reverse_service import _reverse_encoder_arguments

        self.assertIn("p4", _reverse_encoder_arguments("h264_nvenc"))
        self.assertIn("-global_quality", _reverse_encoder_arguments("h264_qsv"))
        self.assertIn("cqp", _reverse_encoder_arguments("h264_amf"))
        self.assertEqual(_reverse_encoder_arguments("libx264")[1], "libx264")


@unittest.skipUnless(shutil.which("ffmpeg"), "FFmpeg absent")
class ExportDecodeTests(unittest.TestCase):
    def test_export_uses_card_decode_for_heavy_inputs_and_retries_without(self) -> None:
        from cuvio.engines.export_engine import ExportEngine, ExportError

        engine = ExportEngine()
        project = Project()
        media = _media()
        project.media[media.id] = media
        project.timeline.clips.append(TimelineClip(
            id="a", media_id=media.id, timeline_start_us=0, source_in_us=0, source_out_us=S))
        engine.hardware_decode = True
        arguments = engine._input_arguments(project, include_titles=False)  # noqa: SLF001
        self.assertIn("-hwaccel", arguments)
        engine.hardware_decode = False
        self.assertNotIn("-hwaccel", engine._input_arguments(project, include_titles=False))  # noqa: SLF001

        attempts: list[bool] = []

        def staged(project, output, progress, cancel, settings):
            attempts.append(engine.hardware_decode)
            if engine.hardware_decode:
                engine.hardware_decode_used = True
                raise ExportError("décodeur matériel refusé")
            Path(output).write_bytes(b"ok")

            class Result:
                duration_us = S

            return Result()

        with tempfile.TemporaryDirectory() as folder, \
                mock.patch.object(engine, "_export_staged", staged):
            engine.export(project, Path(folder) / "sortie.mp4")
            self.assertEqual(attempts, [True, False])
            self.assertTrue((Path(folder) / "sortie.mp4").is_file())
        self.assertFalse(engine.hardware_decode)


if __name__ == "__main__":
    unittest.main()
