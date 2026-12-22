"""V1.9.0 : retouche des sous-titres sans gel, démarrage plus rapide."""
from __future__ import annotations

import os
import threading
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtWidgets import QApplication, QHeaderView  # noqa: E402

from cuvio.core.models import Project, SubtitleCue, SubtitleWord  # noqa: E402

ROOT = Path(__file__).resolve().parents[2]
S = 1_000_000


def _app():
    return QApplication.instance() or QApplication([])


def test_version():
    import cuvio
    assert cuvio.__version__.startswith(("1.9", "1.10", "1.11", "1.12", "1.13"))


def _window(count=65):
    from cuvio.ui.subtitle_window import SubtitleWindow

    _app()
    project = Project()
    project.subtitles = [SubtitleCue(start_us=i * S, end_us=i * S + 900_000, text=f"Phrase {i}",
                                     words=[SubtitleWord("Phrase", i * S, i * S + 300_000, 0.99)])
                         for i in range(count)]
    window = SubtitleWindow()
    window.set_project(project)
    return window


def test_editing_one_cue_reuses_the_table_cells():
    window = _window()
    window.table.selectRow(10)
    before = [window.table.item(row, 4) for row in range(window.table.rowCount())]
    sent = []
    window.subtitlesChanged.connect(lambda cues, *_a: sent.append(cues))
    window.text_edit.setPlainText("Texte corrigé")
    window._apply_editor()  # noqa: SLF001
    after = [window.table.item(row, 4) for row in range(window.table.rowCount())]
    assert all(a is b for a, b in zip(before, after))
    assert window.table.item(10, 4).text() == "Texte corrigé"
    assert sent and sent[-1][10].text == "Texte corrigé"
    assert window._selected_rows() == [10]  # noqa: SLF001


def test_columns_fit_their_content_again_after_a_refresh():
    window = _window()
    header = window.table.horizontalHeader()
    modes = [header.sectionResizeMode(c) for c in range(window.table.columnCount())]
    window._refresh_table()  # noqa: SLF001
    assert modes[0] == QHeaderView.ResizeMode.ResizeToContents
    assert [header.sectionResizeMode(c) for c in range(window.table.columnCount())] == modes
    assert window.table.updatesEnabled() and not window.table.signalsBlocked()


def test_rows_follow_deletions():
    window = _window(5)
    window._cues = window._cues[:3]  # noqa: SLF001
    window._refresh_table()  # noqa: SLF001
    assert window.table.rowCount() == 3
    assert [window.table.item(r, 0).text() for r in range(3)] == ["1", "2", "3"]


def test_title_cache_is_never_pruned_on_the_interface_thread(tmp_path):
    from cuvio.services.title_texture_cache import TitleTextureCache

    cache = TitleTextureCache.__new__(TitleTextureCache)
    cache._lock = threading.Lock()  # noqa: SLF001
    seen = []
    done = threading.Event()

    def prune():
        seen.append(threading.current_thread() is threading.main_thread())
        done.set()

    cache._prune = prune  # noqa: SLF001
    cache._prune_soon()  # noqa: SLF001
    assert done.wait(5) and seen == [False]


def test_installer_ships_compiled_python():
    script = (ROOT / "developpement" / "installateur" / "CONSTRUIRE_INSTALLATEUR.ps1").read_text(
        encoding="utf-8-sig")
    removal = script.index('-Filter "__pycache__" | Remove-Item')
    compiled = script.index("compileall -q -j 0 --invalidation-mode checked-hash")
    package = script.index('$pack = Join-Path $Build "paquet"')
    assert removal < compiled < package
