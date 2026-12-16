"""V0.18.12 : récupération après plantage, mémoire des sous-titres à l'export,
interface de Claude (activité, tâches, stop, crédits, test des clés)."""

import json
import threading
import time

from cuvio.core.models import Project
from cuvio.services.autosave_manager import AutosaveManager, RecoveryCandidate, _newer_than
from cuvio.services.subtitle_track_cache import _FrameBudget


def test_autosave_keeps_previous_versions_and_falls_back(tmp_path):
    manager = AutosaveManager(tmp_path)
    project = Project(name="Essai")
    for _ in range(4):
        path = manager.save(project, None)
    assert path.with_name(path.name + ".1").exists()
    assert path.with_name(path.name + ".2").exists()
    assert not path.with_name(path.name + ".3").exists()
    path.write_text("{abîmé", encoding="utf-8")          # dernière sauvegarde cassée
    loaded = manager.load(RecoveryCandidate(path, project.id, "Essai", "", None))
    assert loaded.id == project.id
    manager.remove(project.id)
    assert not list(tmp_path.glob("*.autosave.cuvio.json*"))


def test_set_aside_instead_of_delete(tmp_path):
    manager = AutosaveManager(tmp_path)
    project = Project(name="Essai")
    manager.save(project, None)
    kept = manager.set_aside(project.id)
    assert kept is not None and kept.exists() and kept.parent.name == "Ignorées"
    assert manager.latest_recovery() is None


def test_session_marker_detects_crash(tmp_path):
    manager = AutosaveManager(tmp_path)
    assert manager.start_session("0.18.12") is None      # notre propre marqueur
    (tmp_path / "session-en-cours.json").write_text(
        json.dumps({"pid": 999999, "version": "0.18.11", "started": "x"}), encoding="utf-8")
    previous = manager.start_session("0.18.12")
    assert previous and previous["version"] == "0.18.11"
    manager.end_session()
    assert not (tmp_path / "session-en-cours.json").exists()
    assert manager.start_session("0.18.12") is None


def test_newer_than_saved_file(tmp_path):
    saved = tmp_path / "p.cuvio"
    saved.write_text("x")
    assert _newer_than("2999-01-01T00:00:00+00:00", str(saved))
    assert not _newer_than("2000-01-01T00:00:00+00:00", str(saved))
    assert _newer_than("2000-01-01T00:00:00+00:00", None)


def test_frame_budget_throttles_and_never_deadlocks():
    budget = _FrameBudget(100)
    assert budget.take(60, wait=False) == 60
    assert budget.take(60, wait=False) == 0
    released = []

    def later():
        time.sleep(0.3)
        budget.give(60)
        released.append(1)

    threading.Thread(target=later).start()
    started = time.monotonic()
    assert budget.take(60, wait=True) == 60
    assert released and time.monotonic() - started < 2.5
    started = time.monotonic()
    assert budget.take(60, wait=True) == 60        # budget plein : forcé après 3 s
    assert budget.forced == 1 and time.monotonic() - started >= 2.9


# -- interface de Claude ------------------------------------------------------------------


class _History:
    def __init__(self):
        self._undo = []


class _Controller:
    def __init__(self):
        self.history = _History()

    def undo(self):
        self.history._undo.pop()


def _link():
    class Window:
        controller = _Controller()

    class Link:
        window = Window()

    return Link()


def test_activity_undo_until_here():
    from cuvio.ui.claude_panel import ClaudeActivity

    link = _link()
    stack = link.window.controller.history._undo
    stack.append("action de Clément")
    activity = ClaudeActivity(link)
    activity.started("add_title")
    stack.append("Claude : Titre")
    activity.finished({"tool": "add_title", "ok": True, "ms": 120})
    activity.started("add_sound")
    stack.append("Claude : Son")
    activity.finished({"tool": "add_sound", "ok": True, "ms": 80})
    activity.started("cut_ranges")
    activity.finished({"tool": "cut_ranges", "ok": False, "error": "chevauchement", "ms": 5})
    first = activity.entries[0]
    assert first["changed"] and not activity.entries[2]["changed"]
    assert activity.steps_to_undo(first) == 2
    assert activity.undo_until(first) == 2
    assert stack == ["action de Clément"]          # l'action de Clément est gardée


def test_credit_rows(tmp_path):
    import json as _json

    from cuvio.core.models import MediaAsset
    from cuvio.ui.claude_panel import credits_text, project_credit_rows

    image = tmp_path / "colisee.jpg"
    image.write_bytes(b"x")
    (tmp_path / "colisee.jpg.credit.json").write_text(_json.dumps({
        "title": "Colisée", "author": "Ana", "license": "CC BY 4.0", "source": "wikimedia",
        "page_url": "http://w", "credit_required": True,
        "credit_line": "« Colisée » par Ana — CC BY 4.0 (wikimedia) — http://w"}),
        encoding="utf-8")
    project = Project(name="Essai")
    media = MediaAsset(id="m1", source_path=str(image), filename="colisee.jpg",
                       duration_us=1_000_000, width=10, height=10, fps_numerator=25)
    project.media[media.id] = media
    rows = project_credit_rows(project)
    assert rows and rows[0]["auteur"] == "Ana" and not rows[0]["utilise"]
    assert credits_text(rows) == ""                # pas dans le montage : pas de crédit


def test_check_banks_reports_each_bank(monkeypatch):
    import io
    import urllib.error

    from cuvio.claude_connector import web_visuals
    from cuvio.ui.claude_panel import check_banks

    monkeypatch.setattr(web_visuals, "stored_keys", lambda settings=None: {"pixabay": "p"})

    def get_json(url):
        if "freesound" in url:
            raise urllib.error.HTTPError(url, 401, "x", {}, io.BytesIO(b'{"detail":"Invalid token"}'))
        return {"results": [], "hits": [], "query": {"pages": {}}}

    rows = {row["banque"]: row for row in check_banks({"freesound": "mauvaise"}, get_json=get_json)}
    assert rows["Pexels"]["ok"] is None
    assert rows["Pixabay"]["ok"] is True
    assert rows["Freesound"]["ok"] is False and "Invalid token" in rows["Freesound"]["detail"]
    assert rows["Openverse (sons)"]["ok"] is True


def test_window_menus_dialogs_and_stop(monkeypatch):
    import os
    import tempfile

    from PySide6.QtWidgets import QApplication

    app = QApplication.instance() or QApplication([])
    os.environ["LOCALAPPDATA"] = tempfile.mkdtemp(prefix="cd01812-")
    os.environ["CUVIO_NO_TOUR"] = "1"
    from cuvio.ui.main_window import MainWindow

    monkeypatch.setattr(MainWindow, "_offer_recovery", lambda self: None)
    win = MainWindow()
    try:
        app.processEvents()
        center = next(v for v in vars(win).values() if type(v).__name__ == "CommandCenter")
        ids = {c.id for c in center.registry}
        assert {"claude.activity", "claude.stop", "claude.credits", "claude.sounds"} <= ids
        link = win.claude_link
        link.show_activity()
        link.activity.started("add_title")
        link._on_called({"tool": "add_title", "ok": False, "error": "refusé", "ms": 3})
        app.processEvents()
        assert link.activity.dialog.tree.topLevelItemCount() == 1
        assert "refusée" in link.badge.text()
        link.show_credits()
        link.show_online_sounds()
        link.edit_keys()
        app.processEvents()

        # une tâche de fond visible puis annulée par Stop Claude
        import threading as _threading

        gate = _threading.Event()
        job = link.tools.editor.jobs.start("essai", "Analyse des rushs",
                                           lambda job: gate.wait(5) and None)
        link.jobs_bar.refresh()
        assert not link.jobs_bar.isHidden() and "Analyse des rushs" in link.jobs_bar.label.text()
        link.set_enabled(True, quiet=True)
        link.stop_claude()
        assert job.cancel.is_set() and not link.enabled
        gate.set()
        job.done.wait(5)
        link.jobs_bar.refresh()
        assert link.jobs_bar.isHidden()
    finally:
        win.claude_link.shutdown()
        win.close()
        win.deleteLater()
        app.processEvents()


def test_recovery_dialog_after_crash(monkeypatch, tmp_path):
    import os

    from PySide6.QtWidgets import QApplication, QMessageBox

    app = QApplication.instance() or QApplication([])
    os.environ["CUVIO_NO_TOUR"] = "1"
    from cuvio.ui.main_window import MainWindow

    monkeypatch.setattr(MainWindow, "_offer_recovery", lambda self: None)
    win = MainWindow()
    try:
        manager = win.controller.autosave_manager
        manager.root = tmp_path
        lost = Project(name="Vlog perdu")
        manager.save(lost, None)
        win._previous_session = {"version": "0.18.11", "started": "x"}
        seen = {}

        def fake_exec(box):
            seen["text"] = box.text()
            seen["title"] = box.windowTitle()
            for button in box.buttons():
                if button.text() == "Récupérer":
                    button.click()
            return 0

        monkeypatch.setattr(QMessageBox, "exec", fake_exec)
        win._recovery_dialog()
        app.processEvents()
        assert seen["title"] == "Récupération après plantage"
        assert "ne s'est pas fermé normalement" in seen["text"] and "Vlog perdu" in seen["text"]
        assert win.controller.project.name == "Vlog perdu"
    finally:
        win.controller._set_dirty(False)
        win.claude_link.shutdown()
        win.close()
        win.deleteLater()
        app.processEvents()
