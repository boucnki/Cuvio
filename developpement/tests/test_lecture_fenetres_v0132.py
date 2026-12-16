"""V0.13.2 : lecture par fenêtres (longs montages de nombreux rushes), vidéos
de téléphone par la carte, sélection multiple dans l'explorateur de médias."""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtWidgets import QApplication  # noqa: E402

from cuvio.core.models import Project, TimelineClip  # noqa: E402
from cuvio.core.models.media import MediaAsset  # noqa: E402
from cuvio.core.timecode import floor_to_frame, frame_index_at, frame_start_us  # noqa: E402

S = 1_000_000


def _app():
    return QApplication.instance() or QApplication([])


def _asset(media_id: str, duration_us: int = 20 * S, path: str = __file__,
           audio: bool = True) -> MediaAsset:
    return MediaAsset.from_dict({
        "id": media_id, "source_path": path, "filename": f"{media_id}.mp4",
        "duration_us": duration_us, "width": 1920, "height": 1080,
        "fps_numerator": 30, "fps_denominator": 1, "has_video": True, "has_audio": audio})


def _vlog(count: int, clip_us: int = 5 * S) -> Project:
    project = Project()
    for index in range(count):
        media_id = f"m{index}"
        project.media[media_id] = _asset(media_id)
        project.timeline.clips.append(TimelineClip(
            id=f"c{index}", media_id=media_id, timeline_start_us=index * clip_us,
            source_in_us=0, source_out_us=clip_us))
    return project


class WindowPlanTests(unittest.TestCase):
    def test_many_sources_are_split_in_small_contiguous_windows(self) -> None:
        from cuvio.services.playback_windows import MAX_VIDEO_SOURCES, playback_windows

        project = _vlog(80)
        windows = playback_windows(project, 0)
        self.assertGreater(len(windows), 10)
        self.assertEqual(windows[0][0], 0)
        self.assertEqual(windows[-1][1], project.timeline.duration_us)
        for (_a, b), (c, _d) in zip(windows, windows[1:]):
            self.assertEqual(b, c)                        # aucun trou
        starts = {clip.timeline_start_us for clip in project.timeline.clips}
        for start, end in windows:
            sources = {c.media_id for c in project.timeline.clips
                       if c.timeline_end_us > start and c.timeline_start_us < end}
            self.assertLessEqual(len(sources), MAX_VIDEO_SOURCES)
            self.assertTrue(start == 0 or start in starts)  # coupe au début d'un clip
            self.assertEqual(start, floor_to_frame(start, 30, 1))

    def test_small_project_keeps_a_single_window(self) -> None:
        from cuvio.services.playback_windows import playback_windows

        project = _vlog(4)
        self.assertEqual(playback_windows(project, 2 * S), [(2 * S, 20 * S)])
        # Le même rush utilisé 20 fois ne compte qu'une fois.
        project = _vlog(1)
        for index in range(1, 20):
            project.timeline.clips.append(TimelineClip(
                id=f"r{index}", media_id="m0", timeline_start_us=index * 5 * S,
                source_in_us=0, source_out_us=5 * S))
        self.assertEqual(len(playback_windows(project, 0)), 1)

    def test_audio_and_clip_caps(self) -> None:
        from cuvio.services.playback_windows import playback_windows

        project = _vlog(30)
        self.assertLess(len(playback_windows(project, 0, kind="audio")),
                        len(playback_windows(project, 0, kind="video")))
        # Un même rush coupé en 60 petits morceaux : limite du nombre de clips.
        project = _vlog(1)
        project.timeline.clips = [
            TimelineClip(id=f"p{index}", media_id="m0", timeline_start_us=index * S // 2,
                         source_in_us=0, source_out_us=S // 2)
            for index in range(60)]
        self.assertGreater(len(playback_windows(project, 0)), 1)

    def test_never_cuts_inside_a_transition(self) -> None:
        from cuvio.core.models import TimelineTransition
        from cuvio.core.transitions import transition_render_window_us
        from cuvio.services.playback_windows import playback_windows

        project = _vlog(20)
        for index in range(19):
            project.timeline.transitions.append(TimelineTransition.from_dict({
                "id": f"t{index}", "kind": "crossfade", "duration_us": 800_000,
                "outgoing_clip_id": f"c{index}", "incoming_clip_id": f"c{index + 1}"}))
        busy = [w for t in project.timeline.transitions
                if (w := transition_render_window_us(project, t)) is not None]
        self.assertTrue(busy)
        windows = playback_windows(project, 0)
        for start, _end in windows[1:]:
            self.assertFalse(any(a <= start <= b for a, b in busy), start)


class _Clock:
    def __init__(self) -> None:
        self.started = threading.Event()
        self.started.set()
        self.position_us = 10**12


class _Frames:
    capacity = 64
    depth = 1

    def __init__(self) -> None:
        self.positions: list[int] = []

    def put(self, frame, _stop) -> bool:
        self.positions.append(int(frame.position_us))
        return True


class _Audio:
    buffered_bytes = 10**9

    def __init__(self) -> None:
        self.data = bytearray()

    def enqueue(self, chunk, _stop) -> bool:
        self.data += chunk
        return True


def _session(start_us: int = 0):
    from cuvio.infrastructure.live_playback_backend import ProcessRegistry

    return SimpleNamespace(
        generation=1, start_us=start_us, stop_event=threading.Event(), clock=_Clock(),
        registry=ProcessRegistry(), frame_buffer=_Frames(), decoded_frames=0,
        frame_duration_us=33_333, audio_device=_Audio(), audio_sample_rate=48_000,
        audio_channel_count=2, audio_bytes_per_sample=2, audio_pcm_format="s16",
        cached_frames=0)


@unittest.skipUnless(shutil.which("ffmpeg"), "FFmpeg requis")
class RealWindowedPlaybackTests(unittest.TestCase):
    """Les fenêtres s'enchaînent à l'image et à l'échantillon près."""

    @classmethod
    def setUpClass(cls) -> None:
        _app()
        cls.folder = Path(tempfile.mkdtemp(prefix="cuvio-fenetres-"))
        cls.paths = []
        for index in range(9):
            path = cls.folder / f"r{index}.mp4"
            subprocess.run([
                "ffmpeg", "-v", "error", "-y", "-f", "lavfi",
                "-i", "testsrc2=s=192x108:r=30:d=1.5",
                "-f", "lavfi", "-i", f"sine=f={300 + index * 40}:d=1.5:r=48000",
                "-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv420p",
                "-c:a", "aac", "-shortest", str(path)], check=True)
            cls.paths.append(path)

    @classmethod
    def tearDownClass(cls) -> None:
        shutil.rmtree(cls.folder, ignore_errors=True)

    def _project(self) -> Project:
        from cuvio.engines.timeline_engine import TimelineEngine
        from cuvio.services.media_library import MediaLibrary

        project = Project()
        project.settings.width, project.settings.height = 320, 180
        project.settings.fps_numerator, project.settings.fps_denominator = 30, 1
        library, engine = MediaLibrary(), TimelineEngine(project.timeline)
        for path in self.paths:
            asset, _ = library.import_file(project, str(path))
            engine.insert_media(asset, project.timeline.duration_us)
        return project

    def _play(self, project: Project, start_us: int, sources: int | None):
        from cuvio.infrastructure.live_playback_backend import (
            LiveAudioWorker,
            LiveVideoWorker,
        )
        from cuvio.services import playback_windows as pw
        from cuvio.services.live_preview_service import LivePreviewService

        session = _session(start_us)
        service = LivePreviewService()
        video = LiveVideoWorker(service, project, session, start_us,
                                project.timeline.duration_us)
        audio = LiveAudioWorker(service, project, session)
        errors = []
        video.signals.error.connect(lambda _g, m: errors.append(m))
        audio.signals.error.connect(lambda _g, m: errors.append(m))
        patches = [mock.patch.object(pw, "MAX_VIDEO_SOURCES", sources or 10**6),
                   mock.patch.object(pw, "MAX_AUDIO_SOURCES", sources or 10**6),
                   mock.patch.object(pw, "MIN_WINDOW_US", 1_000_000)]
        for patch in patches:
            patch.start()
        try:
            threads = [threading.Thread(target=video.run), threading.Thread(target=audio.run)]
            for thread in threads:
                thread.start()
            for thread in threads:
                thread.join(120)
        finally:
            for patch in patches:
                patch.stop()
        return session, video, errors

    def test_windows_chain_without_missing_or_double_frames(self) -> None:
        import numpy as np

        project = self._project()
        start = 700_000   # pas sur une image ronde, comme après un clic
        session, video, errors = self._play(project, start, sources=2)
        self.assertEqual(errors, [])
        self.assertGreater(len(video._windows), 3)  # noqa: SLF001
        indices = [frame_index_at(p, 30, 1) for p in session.frame_buffer.positions]
        first = frame_index_at(start, 30, 1)
        last = first
        while frame_start_us(last, 30, 1) < project.timeline.duration_us:
            last += 1
        self.assertEqual(indices, list(range(first, last)))
        samples = len(session.audio_device.data) // 4
        self.assertEqual(samples, round(project.timeline.duration_us * 48_000 / S)
                         - round(start * 48_000 / S))
        # Même son qu'une lecture d'un seul tenant (à l'arrondi près).
        single, _video, _errors = self._play(project, start, sources=None)
        self.assertEqual(len(single.audio_device.data), len(session.audio_device.data))
        a = np.frombuffer(bytes(single.audio_device.data), dtype="<i2").astype(np.int32)
        b = np.frombuffer(bytes(session.audio_device.data), dtype="<i2").astype(np.int32)
        self.assertLess(np.count_nonzero(np.abs(a - b) > 64), len(a) // 200)


class WatchdogTests(unittest.TestCase):
    def test_no_first_frame_stops_ffmpeg_and_reports(self) -> None:
        from cuvio.infrastructure.live_playback_backend import LiveVideoWorker

        _app()
        project = _vlog(2)
        session = _session()
        script = Path(tempfile.mkdtemp()) / "graphe.txt"
        script.write_text("", encoding="utf-8")
        prepared = SimpleNamespace(
            command=[sys.executable, "-c", "import time; time.sleep(60)"],
            filter_script_path=script, width=4, height=4, fps_numerator=30,
            fps_denominator=1, frame_size=64)
        service = mock.MagicMock()
        service.build_video_command.return_value = prepared
        worker = LiveVideoWorker(service, project, session, 0, project.timeline.duration_us)
        worker.FIRST_FRAME_TIMEOUT_S = 0.5
        worker._windows = [(0, project.timeline.duration_us)]  # noqa: SLF001
        error, produced = worker._run_stream(hardware_decode=False)  # noqa: SLF001
        self.assertFalse(produced)
        self.assertIn("Aucune image", error)


@unittest.skipUnless(shutil.which("ffmpeg") and shutil.which("ffprobe"), "FFmpeg requis")
class PhoneRotationTests(unittest.TestCase):
    """Voie « carte » d'une vidéo tournée : réduite telle qu'enregistrée puis
    tournée ; même image que la rotation automatique de FFmpeg (le test
    remplace la réduction sur la carte par la même réduction au processeur)."""

    def _frame(self, path: Path, chain: str, *, autorotate: bool) -> bytes:
        command = ["ffmpeg", "-v", "error"]
        if not autorotate:
            command.append("-noautorotate")
        command += ["-i", str(path), "-vf", chain + ",format=rgb24", "-frames:v", "1",
                    "-f", "rawvideo", "pipe:1"]
        return subprocess.run(command, capture_output=True, check=True).stdout

    def test_rotation_matches_ffmpeg_autorotate(self) -> None:
        import numpy as np

        from cuvio.infrastructure.ffprobe_service import stream_rotation
        from cuvio.services.hardware_profile import fit_size
        from cuvio.services.live_preview_service import gpu_rotation_filters

        folder = Path(tempfile.mkdtemp(prefix="cuvio-rotation-"))
        try:
            source = folder / "s.mp4"
            subprocess.run([
                "ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i",
                "testsrc2=s=640x360:r=30:d=0.2", "-c:v", "libx264", "-preset", "ultrafast",
                "-pix_fmt", "yuv420p", str(source)], check=True)
            for display in (90, -90, 180):
                path = folder / f"r{display}.mp4"
                subprocess.run(["ffmpeg", "-v", "error", "-y", "-display_rotation:v:0",
                                str(display), "-i", str(source), "-c", "copy", str(path)],
                               check=True)
                probe = subprocess.run(
                    ["ffprobe", "-v", "error", "-select_streams", "v:0", "-show_streams",
                     "-print_format", "json", str(path)],
                    capture_output=True, text=True, check=True)
                rotation = stream_rotation(json.loads(probe.stdout)["streams"][0])
                display_w, display_h = (360, 640) if rotation in (90, 270) else (640, 360)
                width, height = fit_size(display_w, display_h, 200, 200)
                coded = (height, width) if rotation in (90, 270) else (width, height)
                reference = self._frame(path, f"scale={width}:{height}", autorotate=True)
                card = self._frame(
                    path, f"scale={coded[0]}:{coded[1]}" + gpu_rotation_filters(rotation),
                    autorotate=False)
                self.assertEqual(len(reference), len(card), rotation)
                a = np.frombuffer(reference, dtype=np.uint8).astype(np.int16)
                b = np.frombuffer(card, dtype=np.uint8).astype(np.int16)
                self.assertLess(float(np.mean(np.abs(a - b))), 4.0, rotation)
        finally:
            shutil.rmtree(folder, ignore_errors=True)

    def test_card_command_for_a_phone_video(self) -> None:
        from cuvio.services.hardware_profile import HardwareProfile, set_profile_for_tests
        from cuvio.services.live_preview_service import LivePreviewService

        set_profile_for_tests(HardwareProfile(
            key="t", gpus=["Carte"], cpu_threads=8, scale_backend="cuda",
            scale_template=None, scale_codecs=["hevc"]))
        try:
            project = Project()
            project.settings.width, project.settings.height = 2160, 3840
            project.settings.fps_numerator, project.settings.fps_denominator = 30, 1
            media = MediaAsset(id="m", source_path="/tmp/x.mp4", filename="x.mp4",
                               duration_us=10 * S, width=2160, height=3840, fps_numerator=30,
                               video_codec="hevc", color_transfer="bt709",
                               color_primaries="bt709", rotation=270)
            project.media["m"] = media
            project.timeline.clips.append(TimelineClip(
                id="a", media_id="m", timeline_start_us=0, source_in_us=0,
                source_out_us=2 * S))
            service = LivePreviewService()
            prepared = service.build_video_command(
                project, 0, hardware_decode=True, end_us=S, pixel_format="rgba",
                prepare_package_bridges=False, use_cached_package_bridges=True,
                gpu_scale=True)
            script = prepared.filter_script_path.read_text(encoding="utf-8")
            prepared.filter_script_path.unlink(missing_ok=True)
        finally:
            set_profile_for_tests(None)
        command = prepared.command
        self.assertLess(command.index("-noautorotate"), command.index("-i"))
        # Réduite couchée (largeur > hauteur) puis tournée dans le sens horaire.
        line = next(item for item in script.splitlines() if "scale_cuda" in item)
        width, height = map(int, re.search(r"scale_cuda=w=(\d+):h=(\d+)", line).groups())
        self.assertGreater(width, height)
        self.assertIn("hwdownload,format=yuv420p,transpose=clock[gpu0]", line)

    def test_rotated_phone_video_now_goes_through_the_card(self) -> None:
        from cuvio.services.live_preview_service import gpu_scale_eligible

        media = _asset("p")
        media.video_codec = "hevc"
        media.rotation = 270
        self.assertTrue(gpu_scale_eligible(media, []))


class MediaSelectionTests(unittest.TestCase):
    def test_several_media_selected_are_added_in_list_order(self) -> None:
        from cuvio.ui.media_library_widget import MediaLibraryWidget

        _app()
        widget = MediaLibraryWidget()
        widget.set_media({f"m{i}": _asset(f"m{i}") for i in range(4)})
        emitted = []
        widget.addManyRequested.connect(emitted.append)
        items = [widget.list_widget.item(row) for row in range(widget.list_widget.count())]
        items[2].setSelected(True)
        items[0].setSelected(True)
        self.assertIn("2 médias", widget.add_button.text())
        widget.add_button.click()
        order = [str(item.data(0x0100)) for item in items]
        self.assertEqual(emitted, [[order[0], order[2]]])

    def test_mime_payload_carries_several_ids(self) -> None:
        from cuvio.ui.media_library_widget import media_ids_from_mime

        self.assertEqual(media_ids_from_mime(b"a\nb\n"), ["a", "b"])
        self.assertEqual(media_ids_from_mime(b"seul"), ["seul"])

    def test_controller_places_them_one_after_another_in_one_undo(self) -> None:
        from cuvio.controllers.app_controller import AppController

        _app()
        playback = mock.MagicMock()
        playback.timeline_position_us = 0
        controller = AppController(playback)
        project = controller.project
        for index in range(3):
            project.media[f"m{index}"] = _asset(f"m{index}", duration_us=(index + 2) * S)
        project.timeline.clips.append(TimelineClip(
            id="x", media_id="m0", timeline_start_us=0, source_in_us=0, source_out_us=S))
        added = controller.add_media_list_at(["m1", "m2", "m0"], S, 0)
        self.assertEqual(added, 3)
        clips = sorted(project.timeline.clips, key=lambda c: c.timeline_start_us)
        self.assertEqual([(c.media_id, c.timeline_start_us) for c in clips],
                         [("m0", 0), ("m1", S), ("m2", 4 * S), ("m0", 8 * S)])
        controller.undo()
        self.assertEqual(len(controller.project.timeline.clips), 1)
        # Bouton « Ajouter » : chacun au bout de sa piste.
        self.assertEqual(controller.add_media_list_at(["m1", "m2"]), 2)
        self.assertEqual(controller.project.timeline.duration_us, 8 * S)


if __name__ == "__main__":
    unittest.main()
