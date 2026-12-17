"""V0.10.9.1 : vidéo AV1 (YouTube) : préparation qui restait à 0 %."""

from __future__ import annotations

import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path

from cuvio.core.models import MediaAsset
from cuvio.services.preview_proxy_service import PreparedProxyCommand, PreviewProxyService

S = 1_000_000


def _media(codec: str) -> MediaAsset:
    return MediaAsset(id="m", source_path=__file__, filename="a.mp4", duration_us=10 * S,
                      width=1920, height=1080, fps_numerator=25, video_codec=codec)


class GpuPathTests(unittest.TestCase):
    def test_av1_never_takes_the_nvidia_paths(self) -> None:
        # V0.11.3 : la voie carte dépend du profil mesuré du PC (ici : NVIDIA).
        from cuvio.services.hardware_profile import HardwareProfile, set_profile_for_tests

        set_profile_for_tests(HardwareProfile(scale_backend="cuda", scale_codecs=["h264", "hevc"]))
        self.addCleanup(set_profile_for_tests, None)
        service = PreviewProxyService(cache_root=tempfile.mkdtemp())
        service._hardware_h264_encoder = lambda: "h264_nvenc"
        for kwargs in ({"full_gpu": True}, {"cuda_decode": True}):
            with self.assertRaises(RuntimeError):
                service.build_command(_media("av1"), hardware_decode=True, **kwargs)
            with self.assertRaises(RuntimeError):
                service.build_command(_media("av1"), hardware_decode=True,
                                      ranges=[(0, 2 * S)], **kwargs)
        command = service.build_command(_media("av1"), hardware_decode=True).command
        self.assertNotIn("cuda", command)
        self.assertIn("-hwaccel", service.build_command(
            _media("h264"), hardware_decode=True, full_gpu=True).command)


class WatchdogTests(unittest.TestCase):
    def test_stuck_attempt_is_killed_and_the_next_one_runs(self) -> None:
        from PySide6.QtCore import QCoreApplication

        from cuvio.infrastructure.live_playback_backend import (
            PreviewProxyWorker,
            ProcessRegistry,
        )

        QCoreApplication.instance() or QCoreApplication([])
        work = Path(tempfile.mkdtemp())
        service = PreviewProxyService(cache_root=work)
        calls: list[tuple[bool, bool, bool]] = []

        def build(media, *, hardware_decode, fps_numerator, fps_denominator,
                  full_gpu, cuda_decode, ranges):
            calls.append((full_gpu, cuda_decode, hardware_decode))
            destination = work / "p.preview.mp4"
            temporary = work / f"t{len(calls)}.mp4"
            if len(calls) == 1:  # bloquée : aucune image, ne se termine jamais
                code = "import time; time.sleep(60)"
            else:  # réussit
                code = (f"open({str(temporary)!r},'wb').write(b'x'*4096);"
                        "print('frame=10', flush=True)")
            return PreparedProxyCommand([sys.executable, "-c", code, "-o"],
                                        destination, temporary)

        service.build_command = build
        worker = PreviewProxyWorker(service, _media("h264"), ProcessRegistry(),
                                    threading.Event(), 25, 1)
        worker.STALL_SECONDS = 1.0
        ready: list[str] = []
        worker.signals.ready.connect(lambda _m, path: ready.append(path))
        started = time.monotonic()
        worker.run()
        self.assertLess(time.monotonic() - started, 15)
        self.assertEqual(len(calls), 2)
        self.assertEqual(len(ready), 1)


if __name__ == "__main__":
    unittest.main()
