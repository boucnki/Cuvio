"""V0.17.0 : bibliothèque de sons (pack Cuvio, Ma bibliothèque, onglet Sons)."""
import json
import shutil
import subprocess
from pathlib import Path

import pytest

from cuvio.services import sound_library as sl

PACK = sl.default_pack_folder()


@pytest.fixture()
def library(tmp_path, monkeypatch):
    monkeypatch.setenv("CUVIO_SOUND_DATA", str(tmp_path / "data"))
    return sl.SoundLibrary(user_folder=tmp_path / "lib", data_dir=tmp_path / "data")


def _duration(path: Path) -> float:
    out = subprocess.run(["ffprobe", "-v", "error", "-show_entries", "format=duration",
                          "-of", "default=nw=1:nk=1", str(path)], capture_output=True, text=True)
    return float(out.stdout.strip())


def test_pack_catalogue_is_complete_and_free_of_rights():
    data = json.loads((PACK / "catalogue.json").read_text(encoding="utf-8"))
    sounds = data["sounds"]
    assert len(sounds) >= 500
    assert sum(1 for s in sounds if s["key"].startswith("meme-")) >= 200
    # V0.17.3 : catégories communes, sans « synthèse » ni préfixe « Mèmes › ».
    assert "synthese" not in data["categories"]
    assert not any("›" in label or label.startswith("Mèmes ") for label in data["categories"].values())
    transitions = [s for s in sounds if s["category"] == "transitions"]
    assert any(s["key"].startswith("meme-") for s in transitions)
    assert any(s["title"] == "Whoosh" for s in transitions)
    assert sum(1 for s in sounds if s["key"].startswith("kenney-")) >= 200
    assert len({s["key"] for s in sounds}) == len(sounds)
    assert "CC0" in data["license"] and "mèmes" in data["license"].lower() and (PACK / "LICENCE.txt").is_file()
    for item in sounds:
        path = PACK / item["file"]
        assert path.is_file(), item["key"]
        assert item["category"] in data["categories"]
        assert len(item["peaks"]) == sl.PEAK_COUNT and max(item["peaks"]) == 100
        assert len(item["tags"]) >= 3
    # Durées du catalogue = durées réelles (quelques fichiers suffisent).
    for item in sounds[::9]:
        assert abs(_duration(PACK / item["file"]) - item["duration_us"] / 1e6) < 0.05
    total = sum(p.stat().st_size for p in PACK.glob("*.ogg"))
    assert total < 20_000_000                    # le pack reste léger dans le ZIP


def test_search_is_accent_free_bilingual_and_avoids_false_hits(library):
    def titles(query, category=sl.CATEGORY_ALL):
        return [e.title for e in library.search(query, category)]

    assert titles("whoosh")[0] == "Whoosh"
    assert titles("coeur")[0] == "Battement de cœur" and "Battements de cœur" in titles("coeur")
    assert titles("CŒUR")[0] == "Battement de cœur"
    assert titles("boum")[0].startswith("Explosion")   # synonyme
    assert titles("punch")[0].startswith("Coup de poing")
    assert "« Game over » (voix d'homme)" in titles("game over")
    assert titles("sad trombone")[0].startswith("Trombone triste")
    assert "Frappe au clavier" not in titles("rire")  # « écrire » ne compte pas
    assert titles("") and len(titles("")) == len(library.entries())
    assert all(e.category == "jingles" for e in library.search("", "jingles"))
    # Plusieurs mots dont un inconnu : les sons qui en ont le plus.
    assert titles("explosion zzzz")[0].startswith("Explosion")


def test_favorites_are_kept_between_launches(library, tmp_path):
    library.set_favorite("pack:boing", True)
    again = sl.SoundLibrary(user_folder=tmp_path / "lib", data_dir=tmp_path / "data")
    assert again.is_favorite("pack:boing")
    assert [e.id for e in again.search("", sl.CATEGORY_FAVORITES)] == ["pack:boing"]
    again.set_favorite("pack:boing", False)
    assert not sl.SoundLibrary(user_folder=tmp_path / "lib", data_dir=tmp_path / "data").favorites()


def test_pack_sounds_are_copied_outside_the_install_folder(library, tmp_path):
    entry = library.entry("pack:whoosh")
    first = library.stable_path(entry)
    assert first.is_file() and tmp_path in first.parents
    assert first.parent.name == f"pack-v{library.pack_version}"
    stamp = first.stat().st_mtime_ns
    assert library.stable_path(entry) == first and first.stat().st_mtime_ns == stamp


def test_my_library_copies_scans_and_reuses_its_index(library, tmp_path, monkeypatch):
    source = tmp_path / "sources"
    source.mkdir()
    shutil.copy(PACK / "pop.ogg", source / "gros_rire-01.ogg")
    shutil.copy(PACK / "pop.ogg", source / "notes.txt")          # ignoré
    added = library.add_files([source / "gros_rire-01.ogg", source / "notes.txt"])
    again = library.add_files([source / "gros_rire-01.ogg"])
    assert [p.name for p in added + again] == ["gros_rire-01.ogg", "gros_rire-01 (2).ogg"]
    (library.user_folder / "Rires").mkdir()
    shutil.move(str(again[0]), library.user_folder / "Rires" / "fou rire.ogg")
    entries = library.scan_user()
    assert sorted(e.title for e in entries) == ["Fou rire", "Gros rire 01"]
    rire = next(e for e in entries if e.folder == "Rires")
    assert abs(rire.duration_us - 250_000) < 30_000 and len(rire.peaks) == sl.PEAK_COUNT
    assert "Fou rire" in [e.title for e in library.search("rires")]       # le dossier compte
    assert {e.id for e in library.search("", sl.CATEGORY_USER)} == {e.id for e in entries}
    # Deuxième lecture : rien n'est réanalysé.
    calls = []
    monkeypatch.setattr(library, "_analyse", lambda path: calls.append(path) or {})
    library.scan_user()
    assert calls == []


def _controller(tmp_path):
    from unittest import mock
    from PySide6.QtWidgets import QApplication
    from cuvio.controllers.app_controller import AppController

    QApplication.instance() or QApplication([])
    playback = mock.MagicMock()
    playback.timeline_position_us = 500_000
    return AppController(playback)


def test_sounds_are_placed_without_moving_the_edit(tmp_path):
    controller = _controller(tmp_path)
    timeline = controller.project.timeline
    whoosh, boom = str(PACK / "whoosh.ogg"), str(PACK / "boom-grave.ogg")
    assert controller.add_library_files([whoosh, boom], 1_000_000, None) == 2
    first = sorted(timeline.clips, key=lambda c: c.timeline_start_us)
    assert [(c.track, c.timeline_start_us) for c in first] == [(2, 1_000_000), (2, 1_900_000)]
    # Lâché sur le son déjà posé : autre piste audio (ajoutée), rien ne bouge.
    tracks_before = timeline.audio_track_count
    controller.add_library_files([str(PACK / "pop.ogg")], 1_200_000, 2)
    assert timeline.audio_track_count == tracks_before + 1
    pop = max(timeline.clips, key=lambda c: c.track)
    assert pop.timeline_start_us == 1_200_000 and pop.track != 2
    assert [(c.track, c.timeline_start_us) for c in first] == [(2, 1_000_000), (2, 1_900_000)]
    # Sans position : à la tête de lecture.
    controller.add_library_files([str(PACK / "pop.ogg")])
    assert any(c.timeline_start_us == 500_000 for c in timeline.clips)
    # Un seul Ctrl+Z par ajout.
    count = len(timeline.clips)
    controller.undo()
    assert len(controller.project.timeline.clips) == count - 1


def test_meme_clips_go_on_a_free_video_track(tmp_path):
    clip_path = tmp_path / "meme.mp4"
    subprocess.run(["ffmpeg", "-v", "error", "-f", "lavfi", "-i", "testsrc=s=320x240:d=1:r=30",
                    "-pix_fmt", "yuv420p", str(clip_path)], check=True)
    controller = _controller(tmp_path)
    timeline = controller.project.timeline
    assert controller.add_library_files([str(clip_path)], 0, None) == 1
    assert controller.add_library_files([str(clip_path)], 200_000, None) == 1
    tracks = sorted(c.track for c in timeline.clips)
    assert all(timeline.is_video_track(t) for t in tracks) and tracks[0] != tracks[1]


def test_decoded_preview_matches_the_audio_output(tmp_path):
    from cuvio.ui.sound_preview import decode_pcm

    data = decode_pcm("ffmpeg", str(PACK / "whoosh.ogg"), 48_000, 2, "s16")
    assert abs(len(data) - 0.9 * 48_000 * 4) < 48_000 * 4 * 0.02
    assert len(data) % 4 == 0
    floats = decode_pcm("ffmpeg", str(PACK / "gong.ogg"), 44_100, 1, "f32", max_seconds=2.0)
    assert len(floats) == 2 * 44_100 * 4


def test_preview_waits_for_a_ready_output_and_never_plays_over_the_edit():
    from types import SimpleNamespace
    from unittest import mock
    from PySide6.QtWidgets import QApplication
    from cuvio.infrastructure.live_playback_backend import LivePlaybackEngine
    from cuvio.ui.sound_preview import SoundPreviewPlayer

    QApplication.instance() or QApplication([])
    engine = SimpleNamespace(_shutting_down=False, _play_requested=False,
                             _cached_audio_output=object(),
                             _cached_audio_choices={48_000: "choix"})
    target = LivePlaybackEngine.preview_audio_target
    assert target(engine)[1] == "choix"
    engine._play_requested = True
    assert target(engine) is None
    engine._play_requested, engine._export_busy = False, True
    assert target(engine) is None
    engine._export_busy, engine._cached_audio_choices = False, {}
    assert target(engine) is None

    playback = mock.MagicMock()
    playback.preview_audio_target.return_value = None
    playback.is_playing = True
    player = SoundPreviewPlayer(playback, ffmpeg="ffmpeg")
    messages = []
    player.unavailable.connect(messages.append)
    assert player.play(PACK / "pop.ogg") is False
    assert "pause" in messages[-1] and player.current_path == ""


def test_sound_tab_lists_searches_and_sends_sounds(tmp_path, monkeypatch):
    from PySide6.QtCore import QSettings
    from PySide6.QtWidgets import QApplication
    from cuvio.ui.sound_library_widget import SoundLibraryWidget

    QApplication.instance() or QApplication([])
    library = sl.SoundLibrary(user_folder=tmp_path / "lib", data_dir=tmp_path / "data")
    settings = QSettings(str(tmp_path / "s.ini"), QSettings.Format.IniFormat)
    widget = SoundLibraryWidget(library, settings=settings)
    assert widget.list.count() == len(library.pack_entries())
    widget.search_edit.setText("jingle saxophone")
    widget.refresh()
    assert widget.list.count() == 6
    sent = []
    widget.addRequested.connect(sent.append)
    widget._add_selection()                                  # Entrée : le premier résultat
    assert sent == [["pack:kenney-jingle-sax-1"]]
    widget._toggle_favorite_item(widget.list.item(0))
    assert library.is_favorite("pack:kenney-jingle-sax-1")
    widget.search_edit.clear()
    widget.category_combo.setCurrentIndex(widget.category_combo.findData(sl.CATEGORY_USER))
    assert widget.list.count() == 0 and not widget.empty_label.isHidden()
    assert "vide" in widget.empty_label.text()
    # Fichiers glissés depuis l'Explorateur : copiés dans Ma bibliothèque.
    assert widget.add_files([str(PACK / "pop.ogg")]) == 1
    assert (tmp_path / "lib" / "pop.ogg").is_file()
    widget.deleteLater()


def test_timeline_accepts_sound_drops():
    from PySide6.QtCore import QMimeData
    from PySide6.QtWidgets import QApplication
    from cuvio.ui.timeline_view import TimelineView

    QApplication.instance() or QApplication([])
    mime = QMimeData()
    mime.setData(sl.SOUND_MIME_TYPE, b"pack:whoosh\npack:pop")
    assert TimelineView._accepted_drop(mime)
    assert not TimelineView._accepted_drop(QMimeData())


def test_my_library_folders_become_categories(tmp_path):
    from PySide6.QtCore import QSettings
    from PySide6.QtWidgets import QApplication
    from cuvio.ui.sound_library_widget import SoundLibraryWidget

    QApplication.instance() or QApplication([])
    root = tmp_path / "lib"
    for folder, name in (("Voix", "bruh.ogg"), ("Voix/Anglais", "wow.ogg"), ("Bruitages", "pop.ogg")):
        (root / folder).mkdir(parents=True, exist_ok=True)
        shutil.copy(PACK / "pop.ogg", root / folder / name)
    library = sl.SoundLibrary(user_folder=root, data_dir=tmp_path / "data")
    library.scan_user()
    assert library.user_folders() == ["Bruitages", "Voix"]
    assert {e.title for e in library.search("", "perso:Voix")} == {"Bruh", "Wow"}
    widget = SoundLibraryWidget(library, settings=QSettings(str(tmp_path / "s.ini"),
                                                            QSettings.Format.IniFormat))
    widget._update_folder_categories()
    widget.category_combo.setCurrentIndex(widget.category_combo.findData("perso:Bruitages"))
    assert widget.list.count() == 1
    assert "›" in widget.category_combo.currentText()
    widget.deleteLater()


def test_pack_keeps_kenney_credit_and_sources():
    data = json.loads((PACK / "catalogue.json").read_text(encoding="utf-8"))
    assert "Kenney" in (PACK / "LICENCE.txt").read_text(encoding="utf-8")
    assert all("CC0" in s.get("source", "") or s["key"].startswith("meme-") for s in data["sounds"])
