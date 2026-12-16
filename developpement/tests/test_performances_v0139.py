"""V0.13.9 : clôture de la V0.13, performances.

Grands tuyaux FFmpeg, verrou de Python partagé plus finement, sortie son
gardée éveillée, préparation des sous-titres hors du fil de l'interface et
jamais du reste du projet pendant la lecture ; retours à la ligne choisis
dans le lecteur (Entrée / Suppr) ; mots retrouvés sur un sous-titre coupé
automatiquement sur plusieurs lignes.
"""

from __future__ import annotations

import os
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from unittest import mock

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import numpy as np  # noqa: E402
from PySide6.QtCore import QEvent, QPointF, Qt  # noqa: E402
from PySide6.QtGui import QKeyEvent, QMouseEvent  # noqa: E402
from PySide6.QtWidgets import QApplication  # noqa: E402

from cuvio.core.models import Project, SubtitleCue, SubtitleWord  # noqa: E402
from cuvio.core.subtitle_lines import word_boxes_and_lines, word_boxes_from_alpha  # noqa: E402
from cuvio.core.subtitle_styles import subtitle_style_definition  # noqa: E402
from cuvio.infrastructure.ffmpeg_tools import FFmpegTools, spawn_ffmpeg_process  # noqa: E402

S = 1_000_000


def _app():
    return QApplication.instance() or QApplication([])


def _ffmpeg() -> str:
    try:
        return FFmpegTools.locate().ffmpeg or ""
    except Exception:  # noqa: BLE001
        return ""


def _project(style: str, text: str = "régler en décidant d'être positif.",
             size=(2160, 3840)) -> Project:
    project = Project()
    project.settings.width, project.settings.height = size
    for key, value in subtitle_style_definition(style).track_values().items():
        setattr(project.subtitle_track, key, value)
    project.subtitle_track.burn_in = True
    project.subtitle_track.clamp()
    words = text.split()
    project.subtitles = [SubtitleCue(
        0, 3 * S, text,
        words=[SubtitleWord(w, i * 400_000, (i + 1) * 400_000) for i, w in enumerate(words)])]
    return project


class WordBoxesTests(unittest.TestCase):
    def _image(self, lines):
        """Rectangles d'encre : lines = [[(x0, x1), …] par ligne], 40 px de haut."""

        alpha = np.zeros((200, 600), np.uint8)
        for row, words in enumerate(lines):
            top = 20 + row * 60
            for x0, x1 in words:
                alpha[top:top + 40, x0:x1] = 255
                # lettres : petits creux à l'intérieur du mot
                alpha[top:top + 40, x0 + 10:x0 + 12] = 0
        return alpha

    def test_words_and_lines_in_reading_order(self) -> None:
        alpha = self._image([[(10, 100), (130, 200)], [(20, 80), (110, 300), (330, 380)]])
        boxes, lines, bands = word_boxes_and_lines(alpha, 5)
        self.assertEqual(lines, [0, 0, 1, 1, 1])
        self.assertEqual(len(bands), 2)
        self.assertEqual(boxes[0][:3:2], (10, 100))
        self.assertEqual(boxes[3][0], 110)

    def test_accent_joins_its_line(self) -> None:
        alpha = self._image([[(10, 100), (130, 200)]])
        alpha[8:14, 140:150] = 255          # accent au-dessus du 2e mot
        boxes = word_boxes_from_alpha(alpha, 2)
        self.assertIsNotNone(boxes)
        self.assertEqual(boxes[1][1], 8)

    def test_impossible_split_gives_none(self) -> None:
        alpha = np.zeros((60, 300), np.uint8)
        alpha[10:50, 10:290] = 255           # fond derrière toute la ligne
        self.assertIsNone(word_boxes_from_alpha(alpha, 3))
        self.assertIsNone(word_boxes_from_alpha(np.zeros((10, 10), np.uint8), 1))


class RealCaptionBoxesTests(unittest.TestCase):
    def test_every_word_found_on_real_renders(self) -> None:
        _app()
        os.environ["LOCALAPPDATA"] = tempfile.mkdtemp(prefix="cdcache-")
        from cuvio.engines import subtitle_render as sr
        from cuvio.services.subtitle_word_render import subtitle_word_boxes
        from cuvio.services.title_texture_cache import shared_title_texture_cache

        renderer = shared_title_texture_cache().renderer
        for style in ("emphasis", "clean", "karaoke", "word_boxes", "neon", "block"):
            project = _project(style, size=(1080, 1920))
            layer = sr.subtitle_cue_layers(project, project.subtitles[0])[-1]
            found = subtitle_word_boxes(renderer, layer, project.settings)
            with self.subTest(style=style):
                self.assertIsNotNone(found)
                self.assertEqual(len(found[2]), 5)
                xs = [box[0] for box in found[2]]
                self.assertTrue(all(0 <= box[0] < box[2] <= found[0] for box in found[2]), xs)

    def test_automatic_wrap_keeps_karaoke_on_the_right_line(self) -> None:
        """Texte sans « \\n » coupé par le moteur : chaque mot sur sa ligne
        (la pastille du karaoké était à cheval sur les deux lignes)."""

        _app()
        from cuvio.engines import subtitle_render as sr
        from cuvio.services.subtitle_word_render import (
            _array, _plain, _render, caption_geometry, probe_clip,
        )
        from cuvio.services.title_texture_cache import shared_title_texture_cache

        project = _project("karaoke", "ÇA concerne tout le monde, même ceux-là !", (1080, 1920))
        layer = sr.subtitle_cue_layers(project, project.subtitles[0])[-1]
        renderer = shared_title_texture_cache().renderer
        plain = _plain(layer)
        probe = _render(renderer, probe_clip(plain), project.settings)
        geometry = caption_geometry(probe, plain)
        self.assertIsNotNone(geometry)
        lines = {box.line for box in geometry.words}
        self.assertGreaterEqual(len(lines), 2)
        last = geometry.words[-1]
        self.assertGreater(last.line, 0)
        top, bottom = last.region[1], last.region[3]
        self.assertLessEqual(bottom - top, probe.height * 0.7)
        alpha = _array(probe)[:, :, 3]
        self.assertTrue((alpha[last.ink[1]:last.ink[3], last.ink[0]:last.ink[2]] > 40).any())


@unittest.skipUnless(_ffmpeg(), "FFmpeg est requis")
class LargePipeTests(unittest.TestCase):
    command = None

    def setUp(self) -> None:
        self.command = [_ffmpeg(), "-hide_banner", "-loglevel", "error", "-f", "lavfi",
                        "-i", "testsrc=s=270x480:r=30:d=1", "-f", "rawvideo",
                        "-pix_fmt", "rgba", "pipe:1"]

    def test_frames_read_whole_and_process_ends(self) -> None:
        process = spawn_ffmpeg_process(self.command)
        frames = 0
        while True:
            data = process.stdout.read(270 * 480 * 4)
            if not data:
                break
            self.assertEqual(len(data), 270 * 480 * 4)
            frames += 1
        self.assertEqual(process.wait(timeout=20), 0)
        self.assertEqual(frames, 30)
        process.stdout.close()

    def test_communicate_still_works(self) -> None:
        out, _err = spawn_ffmpeg_process(self.command).communicate(timeout=30)
        self.assertEqual(len(out), 270 * 480 * 4 * 30)

    @unittest.skipUnless(sys.platform.startswith("linux"), "taille du tuyau : Linux")
    def test_pipe_is_large(self) -> None:
        import fcntl

        process = spawn_ffmpeg_process(self.command)
        size = fcntl.fcntl(process.stdout.fileno(), 1032)  # F_GETPIPE_SZ
        process.kill()
        process.wait()
        process.stdout.close()
        self.assertGreaterEqual(size, 256 * 1024)

    def test_can_be_disabled(self) -> None:
        with mock.patch.dict(os.environ, {"CUVIO_LARGE_PIPES": "0"}):
            process = spawn_ffmpeg_process(self.command)
        out, _err = process.communicate(timeout=30)
        self.assertEqual(len(out), 270 * 480 * 4 * 30)

    def test_reading_survives_busy_python_threads(self) -> None:
        """Trois calculs Python en parallèle : la lecture des images continue
        (avant : quelques images par seconde avec le tuyau de 4 Ko de Windows)."""

        previous = sys.getswitchinterval()
        sys.setswitchinterval(0.001)
        stop = threading.Event()

        def spin() -> None:
            value = 0
            while not stop.is_set():
                for index in range(2000):
                    value += index * index

        threads = [threading.Thread(target=spin, daemon=True) for _ in range(3)]
        for thread in threads:
            thread.start()
        try:
            started = time.perf_counter()
            process = spawn_ffmpeg_process(self.command)
            frames = 0
            while process.stdout.read(270 * 480 * 4):
                frames += 1
            elapsed = time.perf_counter() - started
            process.wait(timeout=20)
            process.stdout.close()
        finally:
            stop.set()
            sys.setswitchinterval(previous)
        self.assertEqual(frames, 30)
        self.assertLess(elapsed, 6.0)


class StartupSettingsTests(unittest.TestCase):
    def test_gil_switch_interval_is_short(self) -> None:
        from cuvio import app

        self.assertLessEqual(app.GIL_SWITCH_INTERVAL_S, 0.001)

    def test_silence_device_and_keepalive_switch(self) -> None:
        _app()
        from cuvio.infrastructure.live_playback_backend import SilenceDevice

        device = SilenceDevice()
        data = device.readData(4096)
        self.assertEqual(data, bytes(4096))
        self.assertTrue(device.isSequential())
        self.assertGreater(device.bytesAvailable(), 0)


class MonitorLineEditTests(unittest.TestCase):
    def _canvas(self, style="clean"):
        _app()
        os.environ["LOCALAPPDATA"] = tempfile.mkdtemp(prefix="cdcache-")
        from cuvio.ui.video_monitor import FrameCanvas

        project = _project(style)
        canvas = FrameCanvas()
        canvas.resize(420, 760)
        canvas.set_frame(bytes(270 * 480 * 4), 270, 480)
        canvas.set_context(project, None, int(2.9 * S))
        return canvas, project

    @staticmethod
    def _click(canvas, point: QPointF) -> None:
        canvas.mousePressEvent(QMouseEvent(
            QEvent.Type.MouseButtonPress, point, point, Qt.MouseButton.LeftButton,
            Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier))
        canvas.mouseReleaseEvent(QMouseEvent(
            QEvent.Type.MouseButtonRelease, point, point, Qt.MouseButton.LeftButton,
            Qt.MouseButton.NoButton, Qt.KeyboardModifier.NoModifier))

    def _key(self, canvas, key) -> None:
        canvas.keyPressEvent(QKeyEvent(QEvent.Type.KeyPress, key, Qt.KeyboardModifier.NoModifier))

    def test_click_a_word_then_enter_and_delete(self) -> None:
        for style in ("clean", "emphasis"):
            canvas, project = self._canvas(style)
            cue = project.subtitles[0]
            targets = canvas._subtitle_word_targets(cue.id)
            with self.subTest(style=style):
                self.assertIsNotNone(targets)
                self.assertEqual(len(targets), 5)
                edits = []
                canvas.subtitleTextEditRequested.connect(
                    lambda cue_id, text, label: edits.append((cue_id, text, label)))
                point = targets[2].boundingRect().center()     # « décidant »
                self._click(canvas, point)
                self._click(canvas, point)
                self.assertEqual(canvas._subtitle_word, (cue.id, 2))
                self._key(canvas, Qt.Key.Key_Return)
                self.assertEqual(edits[-1][1], "régler en\ndécidant d'être positif.")
                cue.text = edits[-1][1]
                self._key(canvas, Qt.Key.Key_Delete)
                # V0.13.10 : suit les lignes affichées ; le mot remonte d'une ligne.
                self.assertEqual(edits[-1][1], "régler en décidant\nd'être positif.")
                self._key(canvas, Qt.Key.Key_Left)
                self.assertEqual(canvas._subtitle_word, (cue.id, 1))
                self._key(canvas, Qt.Key.Key_Escape)
                self.assertIsNone(canvas._subtitle_word)

    def test_delete_goes_to_the_word_only_when_one_is_chosen(self) -> None:
        canvas, project = self._canvas()
        event = QKeyEvent(QEvent.Type.ShortcutOverride, Qt.Key.Key_Delete,
                          Qt.KeyboardModifier.NoModifier)
        canvas.event(event)
        self.assertFalse(event.isAccepted())       # Suppr garde son rôle (clip)
        canvas._subtitle_word = (project.subtitles[0].id, 1)
        event = QKeyEvent(QEvent.Type.ShortcutOverride, Qt.Key.Key_Delete,
                          Qt.KeyboardModifier.NoModifier)
        canvas.event(event)
        self.assertTrue(event.isAccepted())
        space = QKeyEvent(QEvent.Type.ShortcutOverride, Qt.Key.Key_Space,
                          Qt.KeyboardModifier.NoModifier)
        canvas.event(space)
        self.assertFalse(space.isAccepted())       # Espace lance toujours la lecture

    def test_controller_sets_one_cue_text_in_one_undo(self) -> None:
        _app()
        from cuvio.controllers.app_controller import AppController

        playback = mock.MagicMock()
        playback.timeline_position_us = 0
        controller = AppController(playback)
        project = controller.project
        project.subtitles = [SubtitleCue(0, S, "un deux trois"), SubtitleCue(S, 2 * S, "quatre")]
        cue_id = project.subtitles[0].id
        self.assertTrue(controller.set_subtitle_text(cue_id, "un\ndeux trois", "Mot à la ligne du dessous"))
        self.assertEqual(controller.project.subtitles[0].text, "un\ndeux trois")
        self.assertFalse(controller.set_subtitle_text(cue_id, "un\ndeux trois"))
        controller.undo()
        self.assertEqual(controller.project.subtitles[0].text, "un deux trois")


class WarmupTests(unittest.TestCase):
    def test_far_window_is_not_built_on_the_interface_thread(self) -> None:
        _app()
        from cuvio.ui import video_monitor as vm

        project = _project("clean")
        project.subtitles = [
            SubtitleCue(i * S, (i + 1) * S, f"phrase numéro {i}") for i in range(200)]
        canvas = vm.FrameCanvas()
        canvas.resize(300, 520)
        canvas.set_frame(bytes(270 * 480 * 4), 270, 480)
        calls = []
        original = vm.nearby_subtitle_titles

        def counting(view, position, *, limit=2):
            calls.append(limit)
            return original(view, position, limit=limit)

        with mock.patch.object(vm, "nearby_subtitle_titles", counting), \
                mock.patch.object(vm.FrameCanvas, "_queue_subtitle_texture_warmup"):
            canvas.set_context(project, None, 0)
        self.assertNotIn(vm.MAX_WARM_SUBTITLE_LAYERS, calls)
        self.assertIsInstance(canvas._subtitle_full_layers, vm._FarSubtitleWindow)
        self.assertGreater(len(canvas._subtitle_full_layers.layers()), 100)

    def test_far_window_waits_for_the_pause(self) -> None:
        _app()
        from cuvio.ui import video_monitor as vm

        canvas = vm.FrameCanvas()
        far = mock.Mock(spec=vm._FarSubtitleWindow)
        far.layers.return_value = ()
        canvas._subtitle_warm_pending = ((), far, Project().settings, 1.0, True)
        canvas._subtitle_texture_warm_loop()
        far.layers.assert_not_called()
        canvas._subtitle_warm_pending = ((), far, Project().settings, 1.0, False)
        canvas._subtitle_texture_warm_loop()
        far.layers.assert_called_once()


if __name__ == "__main__":
    unittest.main()
