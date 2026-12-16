"""V0.17.3 : écoute d'un clic (sans survol), écoute sans rouvrir la sortie
audio, catégories communes, sons posés avec un effet (Secousse, Flash, Zoom
dramatique…)."""
import subprocess
from types import SimpleNamespace
from unittest import mock

import numpy as np
import pytest

from cuvio.services import sound_library as sl

PACK = sl.default_pack_folder()


@pytest.fixture()
def app():
    from PySide6.QtWidgets import QApplication

    return QApplication.instance() or QApplication([])


def test_shared_stream_plays_a_preview_then_falls_back_to_silence(app):
    from cuvio.infrastructure.live_playback_backend import SilenceDevice

    device = SilenceDevice()
    done = []
    device.previewFinished.connect(done.append)
    assert device.readData(8) == bytes(8)
    token = device.inject(b"\x01\x02\x03\x04\x05\x06")
    assert device.preview_active
    assert device.readData(4) == b"\x01\x02\x03\x04"
    assert device.readData(4) == b"\x05\x06\x00\x00"       # fin du son, puis silence
    assert done == [token] and not device.preview_active
    device.inject(b"\x09" * 100)
    device.clear()
    assert device.readData(4) == bytes(4)


def test_preview_uses_the_open_stream_instead_of_a_new_sink(app, monkeypatch):
    from cuvio.infrastructure.live_playback_backend import SilenceDevice
    from cuvio.ui import sound_preview
    from cuvio.ui.sound_preview import SoundPreviewPlayer, scale_pcm

    stream = SilenceDevice()
    choice = SimpleNamespace(sample_rate=48_000, channel_count=2, pcm_format="s16")
    playback = mock.MagicMock()
    playback.preview_audio_target.return_value = (object(), choice)
    playback.preview_audio_stream.return_value = stream
    monkeypatch.setattr(sound_preview, "QAudioSink",
                        mock.MagicMock(side_effect=AssertionError("pas de nouvelle sortie")))
    player = SoundPreviewPlayer(playback, ffmpeg="ffmpeg")
    data = np.full(400, 10_000, dtype=np.int16).tobytes()
    path = str(PACK / "pop.ogg")
    player._cache[(path, 48_000, 2, "s16")] = data
    states = []
    player.playingChanged.connect(states.append)
    assert player.play(path)
    assert player.current_path == path and stream.preview_active
    played = np.frombuffer(stream.readData(len(data)), dtype=np.int16)
    assert int(played[0]) == int(10_000 * player.volume)
    app.processEvents()
    assert states[-1] == "" and player.current_path == ""
    # Arrêt pendant l'écoute : le flux repasse au silence.
    player._cache[(path, 48_000, 2, "s16")] = data
    player.play(path)
    player.stop()
    assert not stream.preview_active
    assert scale_pcm(data, "s16", 1.0) == data


def test_a_click_plays_hover_does_not_and_double_click_adds(app, tmp_path):
    from PySide6.QtCore import QPoint, QSettings, Qt
    from PySide6.QtTest import QTest
    from cuvio.ui.sound_library_widget import SoundLibraryWidget

    library = sl.SoundLibrary(user_folder=tmp_path / "lib", data_dir=tmp_path / "data")
    widget = SoundLibraryWidget(library, settings=QSettings(str(tmp_path / "s.ini"),
                                                            QSettings.Format.IniFormat))
    widget.resize(320, 500)
    widget.show()
    app.processEvents()
    preview = SimpleNamespace(current_path="", played=[], stopped=0)
    preview.play = lambda path: (preview.played.append(path), setattr(preview, "current_path", path))
    preview.stop = lambda: (setattr(preview, "stopped", preview.stopped + 1),
                            setattr(preview, "current_path", ""))
    widget.preview = preview
    assert not hasattr(widget, "hover_action") and not hasattr(widget, "_hover_timer")
    item = widget.list.item(1)
    item_id = widget._id(item)
    centre = widget.list.visualItemRect(item).center()
    QTest.mouseMove(widget.list.viewport(), centre)
    QTest.qWait(400)
    assert preview.played == []                               # le survol ne joue rien
    QTest.mouseClick(widget.list.viewport(), Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier, centre)
    assert len(preview.played) == 1                           # un clic écoute
    QTest.mouseClick(widget.list.viewport(), Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier, centre)
    assert preview.current_path == "" and preview.stopped >= 1  # re-clic : arrêt
    QTest.mouseClick(widget.list.viewport(), Qt.MouseButton.LeftButton,
                     Qt.KeyboardModifier.ControlModifier, centre)
    assert len(preview.played) == 1                           # Ctrl+clic : sélection seule
    sent = []
    widget.addRequested.connect(sent.append)
    played = len(preview.played)
    QTest.mouseDClick(widget.list.viewport(), Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier, centre)
    QTest.mouseRelease(widget.list.viewport(), Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier, centre)
    assert sent and len(preview.played) <= played + 1
    assert "Clic : écouter" in widget._tooltip(widget._entries[item_id])
    widget.close()
    widget.deleteLater()


def test_categories_have_no_meme_prefix_and_whooshes_are_transitions(tmp_path):
    library = sl.SoundLibrary(user_folder=tmp_path / "lib", data_dir=tmp_path / "data")
    labels = library.categories()
    assert "Transitions" in labels.values() and "Voix" in labels.values()
    assert not any("Mèmes ›" in label for label in labels.values())
    transitions = {e.title for e in library.search("", "transitions")}
    assert "Whoosh" in transitions and "Whoosh cinématique" in transitions
    voix = library.search("", "voix")
    assert any(e.id.startswith("pack:kenney-voix") for e in voix)
    assert any(e.id.startswith("pack:meme-") for e in voix)
    assert len(library.search("meme")) >= 200


def _controller(tmp_path):
    from cuvio.controllers.app_controller import AppController

    playback = mock.MagicMock()
    playback.timeline_position_us = 0
    playback.seek_timeline.side_effect = (
        lambda position, **_k: setattr(playback, "timeline_position_us", int(position)))
    controller = AppController(playback)
    return controller


def _video(tmp_path):
    path = tmp_path / "plan.mp4"
    subprocess.run(["ffmpeg", "-v", "error", "-f", "lavfi", "-i", "testsrc=s=320x240:d=4:r=25",
                    "-pix_fmt", "yuv420p", str(path)], check=True)
    return str(path)


def test_a_sound_is_posed_with_a_shake_in_one_undo(app, tmp_path):
    controller = _controller(tmp_path)
    timeline = controller.project.timeline
    assert controller.add_library_files([_video(tmp_path)], 0, None) == 1
    video = timeline.clips[0]
    sound = str(PACK / "meme-vine-boom-ralenti.ogg")
    clips_before = len(timeline.clips)
    assert controller.add_library_sound_with_effect(sound, "secousse", 1_000_000)
    timeline = controller.project.timeline
    shaken = next(c for c in timeline.clips if c.id == video.id)
    assert any(e.kind == "tremblement" for e in shaken.effects)
    audio = [c for c in timeline.clips if not timeline.is_video_track(c.track)]
    assert len(audio) == 1 and abs(audio[0].timeline_start_us - 1_000_000) <= 40_000
    media = controller.project.media[audio[0].media_id]
    assert media.filename == sound.rsplit("/", 1)[-1]           # le son choisi, pas le bruitage
    assert audio[0].duration_us == media.duration_us            # posé entier
    controller.undo()
    timeline = controller.project.timeline
    assert len(timeline.clips) == clips_before
    assert not any(e.kind == "tremblement" for c in timeline.clips for e in c.effects)


def test_flash_and_dramatic_zoom_exist_and_sound_alone_without_video(app, tmp_path):
    from cuvio.core.effect_recipes import RECIPES, SOUND_EFFECT_KEYS

    for key in ("secousse", "flash_blanc", "zoom_dramatique"):
        assert key in RECIPES and key in SOUND_EFFECT_KEYS
    assert RECIPES["zoom_dramatique"].face_anchor
    controller = _controller(tmp_path)
    errors, status = [], []
    controller.errorOccurred.connect(errors.append)
    controller.statusMessage.connect(status.append)
    assert not controller.add_library_sound_with_effect(str(PACK / "whoosh.ogg"), "flash_blanc", 0)
    assert len(controller.project.timeline.clips) == 1 and not errors
    assert any("sans effet" in message for message in status)


def test_sound_tab_offers_effects(app, tmp_path):
    from PySide6.QtCore import QSettings
    from cuvio.ui.sound_library_widget import SoundLibraryWidget

    library = sl.SoundLibrary(user_folder=tmp_path / "lib", data_dir=tmp_path / "data")
    settings = QSettings(str(tmp_path / "s.ini"), QSettings.Format.IniFormat)
    widget = SoundLibraryWidget(library, settings=settings)
    assert widget.current_effect() == ""
    widget.effect_combo.setCurrentIndex(widget.effect_combo.findData("zoom_dramatique"))
    assert widget.current_effect() == "zoom_dramatique"
    assert SoundLibraryWidget(library, settings=settings).current_effect() == "zoom_dramatique"
    sent = []
    widget.effectAddRequested.connect(lambda i, k: sent.append((i, k)))
    widget._add_with_effect("pack:whoosh", "secousse")
    assert sent == [("pack:whoosh", "secousse")]
    widget.deleteLater()
