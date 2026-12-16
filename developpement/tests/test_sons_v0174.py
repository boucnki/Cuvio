"""V0.17.4 : vidéos mèmes dans Ma bibliothèque (vignettes, fond vert détouré
tout seul à la pose)."""
import subprocess
from unittest import mock

import pytest

from cuvio.services import sound_library as sl


@pytest.fixture()
def app():
    from PySide6.QtWidgets import QApplication

    return QApplication.instance() or QApplication([])


def _clip(path, colour="0x00ff00", size="320x180", label=True):
    source = f"color=c={colour}:s={size}:d=1:r=25"
    vf = "drawbox=x=120:y=50:w=80:h=80:color=red:t=fill" if label else "null"
    subprocess.run(["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i", source, "-f", "lavfi",
                    "-i", "sine=f=440:d=1", "-vf", vf, "-shortest", "-pix_fmt", "yuv420p",
                    str(path)], check=True)
    return path


def test_my_library_videos_get_a_thumbnail(app, tmp_path):
    from PySide6.QtCore import QSettings
    from cuvio.ui.sound_library_widget import SoundLibraryWidget

    folder = tmp_path / "lib" / "Fond vert"
    folder.mkdir(parents=True)
    _clip(folder / "Homer recule dans le buisson (fond vert).mp4")
    library = sl.SoundLibrary(user_folder=tmp_path / "lib", data_dir=tmp_path / "data")
    entries = library.scan_user()
    assert len(entries) == 1 and entries[0].kind == "video"
    assert entries[0].thumb and (tmp_path / "data" / "Vignettes").is_dir()
    # Index réutilisé : la vignette reste connue sans nouvelle analyse.
    again = sl.SoundLibrary(user_folder=tmp_path / "lib", data_dir=tmp_path / "data")
    with mock.patch.object(sl.SoundLibrary, "_analyse", side_effect=AssertionError("relu")):
        assert again.scan_user()[0].thumb == entries[0].thumb
    widget = SoundLibraryWidget(library, settings=QSettings(str(tmp_path / "s.ini"),
                                                            QSettings.Format.IniFormat))
    assert widget.thumbnail(entries[0]) is not None
    assert "<img" in widget._tooltip(entries[0])
    assert library.user_folders() == ["Fond vert"]
    widget.deleteLater()


def _controller():
    from cuvio.controllers.app_controller import AppController

    playback = mock.MagicMock()
    playback.timeline_position_us = 0
    return AppController(playback)


def test_green_screen_memes_are_keyed_when_placed(app, tmp_path):
    controller = _controller()
    green = _clip(tmp_path / "Mec qui danse (fond vert).mp4")
    assert controller.add_library_files([str(green)], 0, None) == 1
    clip = controller.project.timeline.clips[0]
    assert clip.chroma_enabled and clip.chroma_color.startswith("#")
    # Sans indice dans le nom, mais des bords tout verts : détouré aussi.
    plain = _clip(tmp_path / "clip.mp4")
    controller.add_library_files([str(plain)], 2_000_000, None)
    assert all(c.chroma_enabled for c in controller.project.timeline.clips)


def test_ordinary_meme_clips_are_not_keyed(app, tmp_path):
    controller = _controller()
    normal = _clip(tmp_path / "Mr Bean applaudit.mp4", colour="0x806040", label=False)
    assert controller.add_library_files([str(normal)], 0, None) == 1
    assert not controller.project.timeline.clips[0].chroma_enabled


def test_a_wrapper_folder_shows_its_subfolders_as_categories(tmp_path):
    root = tmp_path / "lib"
    for folder in ("Cuvio-Memes-Video/Fond vert", "Cuvio-Memes-Video/Cartons", "Voix"):
        (root / folder).mkdir(parents=True)
    _clip(root / "Cuvio-Memes-Video/Fond vert/Homer (fond vert).mp4")
    _clip(root / "Cuvio-Memes-Video/Cartons/Carton « Meanwhile… ».mp4")
    _clip(root / "Voix/bruh.mp4", label=False)
    library = sl.SoundLibrary(user_folder=root, data_dir=tmp_path / "data")
    library.scan_user()
    folders = library.user_folders()
    assert folders == ["Cuvio-Memes-Video/Cartons", "Cuvio-Memes-Video/Fond vert", "Voix"]
    found = library.search("", f"{sl.CATEGORY_USER}:Cuvio-Memes-Video/Fond vert")
    assert [e.title for e in found] == ["Homer (fond vert)"]
