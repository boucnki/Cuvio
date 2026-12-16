"""V0.14.3 : médias manquants — empreinte, dossier retrouvé d'un coup, mire hors
ligne, un seul Ctrl+Z, rassembler le projet."""

from __future__ import annotations

import os
import shutil
import tempfile
import unittest
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtWidgets import QApplication  # noqa: E402

from cuvio.core.models import MediaAsset, Project, TimelineClip  # noqa: E402
from cuvio.engines.offline_media import (  # noqa: E402
    offline_clips_at, offline_media_ids, strip_offline_clips,
)
from cuvio.services.media_relink import (  # noqa: E402
    collection_folder, copy_collection, find_media_in_folder, fingerprint_size,
    media_fingerprint, missing_media, plan_collection, relink_single,
)

S = 1_000_000


def _write(path: Path, size: int, seed: int) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    chunk = bytes((seed + i) % 251 for i in range(4096))
    with path.open("wb") as handle:
        remaining = size
        while remaining > 0:
            handle.write(chunk[: min(4096, remaining)])
            remaining -= 4096
    return path


def _asset(media_id: str, path: Path, fingerprint: str | None = None, **extra) -> MediaAsset:
    values = dict(id=media_id, source_path=str(path), filename=path.name, duration_us=4 * S,
                  width=320, height=180, fps_numerator=25, has_video=True, has_audio=True)
    values.update(extra)
    asset = MediaAsset(**values)
    asset.fingerprint = fingerprint
    return asset


class FingerprintTests(unittest.TestCase):
    def setUp(self) -> None:
        self.root = Path(tempfile.mkdtemp(prefix="cdfp-"))

    def tearDown(self) -> None:
        shutil.rmtree(self.root, ignore_errors=True)

    def test_same_content_same_fingerprint_moved_or_renamed(self) -> None:
        a = _write(self.root / "a.mp4", 3_000_000, 1)
        (self.root / "sub").mkdir()
        b = Path(shutil.copy2(a, self.root / "sub" / "b.mp4"))
        fa, fb = media_fingerprint(a), media_fingerprint(b)
        self.assertEqual(fa, fb)
        self.assertEqual(fingerprint_size(fa), 3_000_000)

    def test_a_different_file_of_the_same_size_differs(self) -> None:
        a = _write(self.root / "a.mp4", 3_000_000, 1)
        b = _write(self.root / "b.mp4", 3_000_000, 2)
        self.assertNotEqual(media_fingerprint(a), media_fingerprint(b))

    def test_only_two_megabytes_are_read(self) -> None:
        a = _write(self.root / "a.bin", 5_000_000, 1)
        with a.open("r+b") as handle:
            handle.seek(2_500_000)
            handle.write(b"\xff" * 10)          # au milieu : non lu, même empreinte
        b = _write(self.root / "b.bin", 5_000_000, 1)
        self.assertEqual(media_fingerprint(a), media_fingerprint(b))

    def test_missing_file_gives_none(self) -> None:
        self.assertIsNone(media_fingerprint(self.root / "absent.mp4"))
        self.assertIsNone(fingerprint_size(None))
        self.assertIsNone(fingerprint_size("abc"))

    def test_small_files_work(self) -> None:
        a = _write(self.root / "tiny.wav", 100, 3)
        self.assertTrue(media_fingerprint(a).startswith("100:"))


class FolderSearchTests(unittest.TestCase):
    def setUp(self) -> None:
        self.root = Path(tempfile.mkdtemp(prefix="cdrl-"))
        self.old = self.root / "ancien"
        self.new = self.root / "nouveau"
        self.a = _write(self.old / "a.mp4", 200_000, 1)
        self.b = _write(self.old / "b.mp4", 200_000, 2)
        self.c = _write(self.old / "c.wav", 50_000, 3)
        self.project = Project()
        for media_id, path in (("a", self.a), ("b", self.b), ("c", self.c)):
            self.project.media[media_id] = _asset(media_id, path, media_fingerprint(path))
        # Les fichiers déménagent (b dans un sous-dossier) ; c est perdu ; un
        # faux « a.mp4 » différent traîne dans un autre dossier.
        self.new.mkdir(parents=True)
        shutil.move(str(self.a), str(self.new / "a.mp4"))
        (self.new / "rushs").mkdir()
        shutil.move(str(self.b), str(self.new / "rushs" / "b.mp4"))
        self.c.unlink()
        _write(self.root / "ailleurs" / "a.mp4", 200_000, 9)

    def tearDown(self) -> None:
        shutil.rmtree(self.root, ignore_errors=True)

    def test_everything_missing_is_listed(self) -> None:
        self.assertEqual(sorted(m.id for m in missing_media(self.project)), ["a", "b", "c"])

    def test_a_folder_finds_the_moved_files_by_name_and_fingerprint(self) -> None:
        report = find_media_in_folder(self.project, self.new)
        self.assertEqual(set(report.found), {"a", "b"})
        self.assertEqual(Path(report.found["b"]).parent.name, "rushs")
        self.assertEqual(report.not_found, ["c"])
        self.assertIn("2 média(s) retrouvé(s)", report.summary)
        self.assertIn("1 toujours introuvable", report.summary)

    def test_a_homonym_with_another_content_is_refused(self) -> None:
        report = find_media_in_folder(self.project, self.root / "ailleurs")
        self.assertEqual(report.found, {})
        self.assertEqual(set(report.different), {"a"})
        self.assertIn("contenu différent", report.summary)

    def test_without_fingerprint_the_name_is_enough(self) -> None:
        self.project.media["a"].fingerprint = None
        report = find_media_in_folder(self.project, self.root / "ailleurs")
        self.assertEqual(set(report.found), {"a"})

    def test_the_whole_root_is_searched_and_the_right_copy_wins(self) -> None:
        report = find_media_in_folder(self.project, self.root)
        self.assertEqual(Path(report.found["a"]).parent.name, "nouveau")

    def test_relinking_one_file_brings_its_neighbours(self) -> None:
        report = relink_single(self.project, "a", self.new / "a.mp4")
        self.assertEqual(set(report.found), {"a", "b"})
        self.assertEqual(report.not_found, ["c"])

    def test_relinking_to_a_different_file_is_flagged(self) -> None:
        report = relink_single(self.project, "a", self.root / "ailleurs" / "a.mp4")
        self.assertEqual(set(report.different), {"a"})
        self.assertNotIn("a", report.found)

    def test_a_missing_folder_finds_nothing(self) -> None:
        report = find_media_in_folder(self.project, self.root / "nexistepas")
        self.assertEqual(sorted(report.not_found), ["a", "b", "c"])
        self.assertEqual(find_media_in_folder(Project(), self.root).summary, "Aucun média manquant.")


class CollectionTests(unittest.TestCase):
    def setUp(self) -> None:
        self.root = Path(tempfile.mkdtemp(prefix="cdcol-"))
        self.project = Project()
        a = _write(self.root / "src" / "a.mp4", 120_000, 1)
        b = _write(self.root / "autre" / "a.mp4", 90_000, 2)       # homonyme
        self.project.media["a"] = _asset("a", a)
        self.project.media["b"] = _asset("b", b)
        self.project.media["gone"] = _asset("gone", self.root / "perdu.mp4")

    def tearDown(self) -> None:
        shutil.rmtree(self.root, ignore_errors=True)

    def test_the_folder_sits_next_to_the_project(self) -> None:
        folder = collection_folder(self.root / "Mon film.cuvio.json")
        self.assertEqual(folder, self.root / "Mon film_medias")
        self.assertEqual(collection_folder(self.root / "x.json").name, "x_medias")

    def test_plan_renames_homonyms_and_skips_missing_files(self) -> None:
        items, skipped = plan_collection(self.project, self.root / "p_medias")
        self.assertEqual([i.destination.name for i in items], ["a.mp4", "a-2.mp4"])
        self.assertEqual(skipped, ["gone"])
        mapping = copy_collection(items)
        self.assertEqual(set(mapping), {"a", "b"})
        for media_id, path in mapping.items():
            self.assertTrue(Path(path).is_file(), media_id)
        self.assertEqual(Path(mapping["b"]).stat().st_size, 90_000)
        # Déjà rassemblé : plus rien à copier.
        for media_id, path in mapping.items():
            self.project.media[media_id].source_path = path
        items, _skipped = plan_collection(self.project, self.root / "p_medias")
        self.assertEqual(items, [])

    def test_copy_reports_progress_and_can_stop(self) -> None:
        items, _ = plan_collection(self.project, self.root / "p_medias")
        seen: list[tuple] = []
        mapping = copy_collection(items, progress=lambda p, i, n: seen.append((p, i, n)),
                                  cancelled=lambda: len(seen) >= 1)
        self.assertEqual(len(mapping), 1)
        self.assertEqual(seen[-1][0], 100)


class OfflineRenderTests(unittest.TestCase):
    def _project(self) -> Project:
        project = Project()
        online = _write(Path(tempfile.mkdtemp(prefix="cdoff-")) / "ok.mp4", 10_000, 1)
        project.media["ok"] = _asset("ok", online)
        project.media["gone"] = _asset("gone", Path("/nulle/part/gone.mp4"))
        project.timeline.clips.append(TimelineClip(
            id="c1", media_id="ok", timeline_start_us=0, source_in_us=0, source_out_us=2 * S))
        project.timeline.clips.append(TimelineClip(
            id="c2", media_id="gone", timeline_start_us=2 * S, source_in_us=0, source_out_us=2 * S))
        project.timeline.clips.append(TimelineClip(
            id="c3", media_id="gone", timeline_start_us=0, source_in_us=0, source_out_us=1 * S,
            track=2))
        return project

    def test_offline_ids_and_clips_under_the_playhead(self) -> None:
        project = self._project()
        self.assertEqual(offline_media_ids(project), {"gone"})
        self.assertEqual([c.id for c in offline_clips_at(project, 3 * S)], ["c2"])
        self.assertEqual([c.id for c in offline_clips_at(project, int(0.5 * S))], ["c3"])
        self.assertEqual(offline_clips_at(project, int(1.5 * S)), [])

    def test_the_render_copy_drops_offline_clips_but_keeps_positions(self) -> None:
        project = self._project()
        data = strip_offline_clips(project.to_dict(), {"gone"})
        copy = Project.from_dict(data)
        self.assertEqual([c.id for c in copy.timeline.clips], ["c1"])
        self.assertEqual(copy.timeline.clips[0].timeline_start_us, 0)
        self.assertEqual(len(project.timeline.clips), 3)          # l'original ne bouge pas
        untouched = project.to_dict()
        self.assertIs(strip_offline_clips(untouched, set()), untouched)
        self.assertIs(strip_offline_clips(untouched, {"absent"}), untouched)


class ControllerRelinkTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self) -> None:
        from cuvio.controllers.app_controller import AppController

        class _Playback:
            timeline_position_us = 0

            def __getattr__(self, name):
                return lambda *a, **k: None

        self.root = Path(tempfile.mkdtemp(prefix="cdctl-"))
        self.controller = AppController(playback=_Playback())
        project = Project()
        a = _write(self.root / "old" / "a.mp4", 60_000, 1)
        b = _write(self.root / "old" / "b.mp4", 60_000, 2)
        project.media["a"] = _asset("a", a, media_fingerprint(a))
        project.media["b"] = _asset("b", b, media_fingerprint(b))
        project.timeline.clips.append(TimelineClip(
            id="c", media_id="a", timeline_start_us=0, source_in_us=0, source_out_us=2 * S))
        (self.root / "new").mkdir()
        shutil.move(str(a), str(self.root / "new" / "a.mp4"))
        shutil.move(str(b), str(self.root / "new" / "b.mp4"))
        self.controller.project = project
        self.controller.timeline_engine.timeline = project.timeline

    def tearDown(self) -> None:
        shutil.rmtree(self.root, ignore_errors=True)

    def test_relinking_a_folder_is_one_undo_step(self) -> None:
        report = self.controller.relink_media_folder(self.root / "new")
        self.assertEqual(set(report.found), {"a", "b"})
        media = self.controller.project.media
        self.assertTrue(media["a"].is_online and media["b"].is_online)
        self.assertEqual(Path(media["a"].source_path).parent.name, "new")
        self.assertEqual(self.controller.history.undo_label, "Médias retrouvés")
        self.controller.undo()
        self.assertFalse(self.controller.project.media["a"].is_online)
        self.assertEqual(Path(self.controller.project.media["a"].source_path).parent.name, "old")

    def test_relinking_one_file_relinks_its_neighbour_too(self) -> None:
        messages: list[str] = []
        self.controller.statusMessage.connect(messages.append)
        report = self.controller.relink_media("a", self.root / "new" / "a.mp4")
        self.assertEqual(set(report.found), {"a", "b"})
        self.assertTrue(messages and "2 média(s) retrouvé(s)" in messages[-1])

    def test_nothing_found_changes_nothing(self) -> None:
        errors: list[str] = []
        self.controller.errorOccurred.connect(errors.append)
        report = self.controller.relink_media_folder(self.root / "vide")
        self.assertEqual(report.found, {})
        self.assertFalse(self.controller.history.can_undo)
        self.assertTrue(errors)

    def test_import_stores_a_fingerprint_and_old_projects_get_one_when_online(self) -> None:
        asset = self.controller.project.media["a"]
        asset.fingerprint = None
        asset.source_path = str(self.root / "new" / "a.mp4")
        self.controller.ensure_media_fingerprints()
        self.assertEqual(asset.fingerprint, media_fingerprint(self.root / "new" / "a.mp4"))
        data = asset.to_dict()
        self.assertEqual(MediaAsset.from_dict(data).fingerprint, asset.fingerprint)

    def test_apply_collected_paths_is_one_undo_step(self) -> None:
        new_a = shutil.copy2(self.root / "new" / "a.mp4", self.root / "a.mp4")
        count = self.controller.apply_media_paths({"a": str(new_a)}, label="Projet rassemblé")
        self.assertEqual(count, 1)
        self.assertEqual(self.controller.project.media["a"].source_path, str(Path(new_a).resolve()))
        self.assertEqual(self.controller.history.undo_label, "Projet rassemblé")


if __name__ == "__main__":
    unittest.main()


from test_registre_commandes_v0140 import _WindowCase  # noqa: E402


class WindowMissingMediaTests(_WindowCase):
    def _load(self) -> Path:
        root = Path(tempfile.mkdtemp(prefix="cdwin-"))
        online = _write(root / "ok.mp4", 10_000, 1)
        project = Project()
        project.media["ok"] = _asset("ok", online)
        project.media["gone"] = _asset("gone", root / "perdu" / "gone.mp4")
        project.timeline.clips.append(TimelineClip(
            id="c1", media_id="ok", timeline_start_us=0, source_in_us=0, source_out_us=2 * S))
        project.timeline.clips.append(TimelineClip(
            id="c2", media_id="gone", timeline_start_us=2 * S, source_in_us=0, source_out_us=2 * S))
        controller = self.window.controller
        controller.project = project
        controller.timeline_engine.timeline = project.timeline
        self.window.playback.set_project(project)
        controller._emit_full_project()
        self.app.processEvents()
        return root

    def tearDown(self) -> None:
        controller = self.window.controller
        controller.project = Project()
        controller.timeline_engine.timeline = controller.project.timeline
        controller.history.clear()
        controller._emit_history()
        self.window.playback.set_project(controller.project)
        controller._emit_full_project()
        self.app.processEvents()

    def test_the_banner_names_the_missing_media_and_the_commands_know(self) -> None:
        self._load()
        banner = self.window.media_widget.missing_banner
        self.assertFalse(banner.isHidden())
        self.assertIn("1 média(s) manquant(s)", banner.text())
        self.commands.refresh()
        self.assertTrue(self.commands.action("media.relink_folder").isEnabled())
        self.assertTrue(self.commands.action("file.collect").isEnabled())
        self.assertIn("Choisis un seul média", self.commands.registry.get("media.relink_one").reason())

    def test_the_player_draws_the_offline_slate_under_the_playhead(self) -> None:
        self._load()
        canvas = self.window.monitor.canvas if hasattr(self.window.monitor, "canvas") else None
        if canvas is None:
            from cuvio.ui.video_monitor import FrameCanvas

            canvas = self.window.monitor.findChild(FrameCanvas)
        self.assertIsNotNone(canvas)
        canvas.set_context(self.window.controller.project, None, 3 * S)
        self.assertEqual([c.id for c in canvas.offline_clips_under_playhead()], ["c2"])
        canvas.set_context(self.window.controller.project, None, 1 * S)
        self.assertEqual(canvas.offline_clips_under_playhead(), [])

    def test_the_playback_render_copy_ignores_offline_clips(self) -> None:
        self._load()
        backend = self.window.playback
        if not hasattr(backend, "_render_project_dict"):
            self.skipTest("lecteur sans rendu")
        rendered = Project.from_dict(backend._render_project_dict())
        self.assertEqual([c.id for c in rendered.timeline.clips], ["c1"])
        self.assertEqual(backend.offline_media, {"gone"})

    def test_relinking_from_the_window_clears_the_banner(self) -> None:
        root = self._load()
        found = _write(root / "retrouve" / "gone.mp4", 10_000, 2)
        self.window.controller.relink_media_folder(found.parent)
        self.app.processEvents()
        self.assertTrue(self.window.media_widget.missing_banner.isHidden())
        self.assertEqual(self.commands.registry.get("media.relink_folder").reason(),
                         "Aucun média ne manque.")
