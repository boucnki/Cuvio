"""V1.2.3 : avis de mise à jour à chaque ouverture."""
from __future__ import annotations

from pathlib import Path

from cuvio.ui import update_ui

ROOT = Path(__file__).resolve().parents[2]


def test_check_happens_at_every_launch_and_periodically():
    assert update_ui.CHECK_INTERVAL_S <= 120          # plus de limite d'une fois par jour
    assert update_ui.RECHECK_EVERY_MS == 3 * 3600 * 1000
    app = (ROOT / "src" / "cuvio" / "app.py").read_text(encoding="utf-8")
    assert "singleShot(3000, window.check_updates_on_startup)" in app


def test_startup_check_only_for_installed_build_and_quiet(monkeypatch):
    calls = []
    controller = update_ui.UpdateController.__new__(update_ui.UpdateController)
    monkeypatch.setattr(controller, "_check", lambda manual: calls.append(manual), raising=False)
    monkeypatch.delenv("CUVIO_INSTALLED", raising=False)
    update_ui.UpdateController.check_on_startup(controller)
    assert calls == []                                  # version dossier : pas d'avis automatique
