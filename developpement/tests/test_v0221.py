"""V0.22.1 : bibliothèque de transitions par grandes catégories (moins de
défilement) et réglage du son des transitions dans le panneau."""

import os
import subprocess
import tempfile
import time

import pytest


@pytest.fixture(scope="module")
def app():
    from PySide6.QtWidgets import QApplication

    return QApplication.instance() or QApplication([])


@pytest.fixture(scope="module")
def window(app):
    os.environ["LOCALAPPDATA"] = tempfile.mkdtemp(prefix="cd0221-")
    os.environ["CUVIO_NO_TOUR"] = "1"
    from PySide6.QtWidgets import QMessageBox

    from cuvio.ui.main_window import MainWindow

    MainWindow._offer_recovery = lambda self: None
    QMessageBox.critical = staticmethod(lambda *args, **kwargs: None)
    win = MainWindow()
    app.processEvents()
    yield win
    win.controller._set_dirty(False)
    win.claude_link.shutdown()
    win.close()
    win.deleteLater()
    app.processEvents()


def _wait(app, predicate, timeout=60.0):
    end = time.time() + timeout
    while time.time() < end:
        app.processEvents()
        if predicate():
            return True
        time.sleep(0.01)
    return False


def test_library_shows_one_card_per_category(app):
    from cuvio.core.transition_library import CATEGORIES, library_items
    from cuvio.ui.transition_library_widget import TransitionCategoryDialog, TransitionLibraryWidget

    widget = TransitionLibraryWidget(lambda kind: 800_000)
    cards = widget.browser._category_cards
    assert 8 <= len(cards) <= len(CATEGORIES)
    assert sum(sum(len(f.items) for f in card.families) for card in cards) == len(library_items())
    # une catégorie s'ouvre avec toutes ses transitions
    families = dict(widget.browser.categories())["Mouvement rapide"]
    dialog = TransitionCategoryDialog("Mouvement rapide", families, lambda kind: 800_000)
    assert len(dialog.cards) == sum(len(f.items) for f in families)
    applied = []
    dialog.applyRequested.connect(lambda kind, d: applied.append(kind))
    dialog.cards[0].applyRequested.emit(dialog.cards[0].item.kind, 800_000)
    assert applied
    # la recherche affiche directement les transitions (familles filtrées)
    widget.browser.search.setText("whip")
    assert widget.browser._cards and not widget.browser._category_cards[0].isVisible()


def test_sound_toggle_in_panel_drives_the_controller(app, window):
    from cuvio.ui.transition_library_widget import SOUND_SETTINGS

    panel = window.inspector_widget.transition_library
    panel.sound_toggle.setChecked(False)
    assert window.controller.auto_transition_sound is False
    window._toggle_transition_sound()
    assert window.controller.auto_transition_sound is True
    assert panel.sound_toggle.isChecked()
    assert SOUND_SETTINGS.enabled()


@pytest.fixture(scope="module")
def two_shots(tmp_path_factory):
    folder = tmp_path_factory.mktemp("plans")
    for name, color in (("A.mp4", "red"), ("B.mp4", "blue")):
        subprocess.run(["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i",
                        f"color=c={color}:s=320x180:r=25:d=2", "-pix_fmt", "yuv420p",
                        str(folder / name)], check=True)
    return folder


def test_remove_sounds_and_sound_leaves_with_its_transition(app, window, two_shots):
    from cuvio.ui.transition_library_widget import SOUND_SETTINGS

    controller = window.controller
    controller.new_project()
    controller.import_media([str(two_shots / "A.mp4"), str(two_shots / "B.mp4")])
    assert _wait(app, lambda: len(controller.project.media) == 2)
    ids = {m.filename: m.id for m in controller.project.media.values()}
    controller.add_media_to_timeline(ids["A.mp4"])
    assert _wait(app, lambda: controller.project.timeline.clips)
    controller.add_media_to_timeline(ids["B.mp4"])
    assert _wait(app, lambda: len(controller.project.timeline.clips) == 2)
    controller.auto_transition_sound = True
    tid = controller.add_transition("mv_whip_left", 800_000, 2_000_000)
    assert len(controller.project.timeline.clips) == 3
    # bouton « Retirer les sons » : un Ctrl+Z
    SOUND_SETTINGS.removeRequested.emit()
    assert len(controller.project.timeline.clips) == 2
    assert controller.project.timeline.transitions
    controller.undo()
    assert len(controller.project.timeline.clips) == 3
    # supprimer la transition enlève aussi son son
    assert controller.remove_transition(tid)
    assert len(controller.project.timeline.clips) == 2
