"""Interface de Claude dans Cuvio (V0.18.12).

- fenêtre « Activité de Claude » : chaque outil appelé, sa durée, réussi ou
  refusé (avec le message), et « Annuler jusqu'ici » ;
- barre des tâches de fond de Claude dans la barre d'état, avec Annuler ;
- « Stop Claude » : arrête les tâches et coupe le pont ;
- « Crédits du projet » : images et sons d'internet utilisés, à copier ;
- « Sons en ligne » : chercher sur Freesound / Openverse, écouter (▶), poser ;
- « Tester les clés » des banques d'images et de sons.
"""

from __future__ import annotations

import threading
import time
from pathlib import Path

from PySide6.QtCore import Qt, QTimer
from PySide6.QtGui import QGuiApplication
from PySide6.QtWidgets import (
    QComboBox,
    QDialog,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPlainTextEdit,
    QProgressBar,
    QPushButton,
    QTreeWidget,
    QTreeWidgetItem,
    QVBoxLayout,
    QWidget,
)

MAX_ENTRIES = 300


def _later(context, function) -> None:
    """Exécute ``function`` sur le fil de l'interface (depuis n'importe quel fil)."""

    QTimer.singleShot(0, context, function)


# -- activité ------------------------------------------------------------------------------


class ClaudeActivity:
    """Journal des appels de Claude, avec le haut de la pile d'annulation d'avant
    chaque appel (pour « Annuler jusqu'ici »)."""

    def __init__(self, link) -> None:
        self.link = link
        self.entries: list[dict] = []
        self._pending: list[tuple[str, object, float]] = []
        self.dialog: ActivityDialog | None = None

    @property
    def history(self):
        return self.link.window.controller.history

    def _top(self):
        stack = getattr(self.history, "_undo", [])
        return stack[-1] if stack else None

    def started(self, method: str) -> None:
        if method.startswith("_"):
            return
        self._pending.append((method, self._top(), time.time()))
        del self._pending[:-20]

    def finished(self, info: dict) -> None:
        tool = str(info.get("tool") or "")
        if tool.startswith("_"):
            return
        before, when = None, time.time()
        for index, (method, top, started) in enumerate(self._pending):
            if method == tool:
                before, when = top, started
                del self._pending[index]
                break
        entry = {**info, "before": before, "when": when,
                 "changed": self._top() is not before}
        self.entries.append(entry)
        del self.entries[:-MAX_ENTRIES]
        if self.dialog is not None:
            self.dialog.add(entry)

    def steps_to_undo(self, entry: dict) -> int | None:
        """Nombre de Ctrl+Z pour revenir à l'état d'avant cet appel, None si trop ancien."""

        stack = list(getattr(self.history, "_undo", []))
        marker = entry.get("before")
        if marker is None:
            return len(stack)
        for index in range(len(stack) - 1, -1, -1):
            if stack[index] is marker:
                return len(stack) - 1 - index
        return None

    def undo_until(self, entry: dict) -> int:
        steps = self.steps_to_undo(entry)
        if not steps:
            return 0
        controller = self.link.window.controller
        for _ in range(steps):
            controller.undo()
        return steps

    def show(self) -> None:
        if self.dialog is None:
            self.dialog = ActivityDialog(self)
        self.dialog.show()
        self.dialog.raise_()


def _label(tool: str) -> str:
    from cuvio.ui.claude_link import ACTIVITY_LABELS

    return ACTIVITY_LABELS.get(tool, tool)


class ActivityDialog(QDialog):
    def __init__(self, activity: ClaudeActivity) -> None:
        super().__init__(activity.link.window)
        self.activity = activity
        self.setWindowTitle("Activité de Claude")
        self.setWindowFlag(Qt.WindowType.Tool, True)
        layout = QVBoxLayout(self)
        intro = QLabel("Ce que Claude fait dans Cuvio, du plus ancien au plus récent. "
                       "Choisis une ligne puis « Annuler jusqu'ici » pour revenir à l'état "
                       "d'avant.")
        intro.setWordWrap(True)
        layout.addWidget(intro)
        self.tree = QTreeWidget()
        self.tree.setHeaderLabels(["Heure", "Action", "Durée", "Résultat"])
        self.tree.setRootIsDecorated(False)
        self.tree.setAlternatingRowColors(True)
        header = self.tree.header()
        header.setSectionResizeMode(3, QHeaderView.ResizeMode.Stretch)
        layout.addWidget(self.tree, 1)
        row = QHBoxLayout()
        self.undo_button = QPushButton("Annuler jusqu'ici")
        self.undo_button.clicked.connect(self._undo_selected)
        copy = QPushButton("Copier le journal")
        copy.clicked.connect(self._copy)
        clear = QPushButton("Effacer")
        clear.clicked.connect(self._clear)
        stop = QPushButton("Stop Claude")
        stop.setToolTip("Arrête les tâches de Claude et coupe son accès à Cuvio.")
        stop.clicked.connect(activity.link.stop_claude)
        for button in (self.undo_button, copy, clear):
            row.addWidget(button)
        row.addStretch(1)
        row.addWidget(stop)
        layout.addLayout(row)
        self.resize(760, 420)
        for entry in activity.entries:
            self.add(entry)

    def add(self, entry: dict) -> None:
        result = "OK" if entry.get("ok") else f"Refusé : {entry.get('error') or '?'}"
        if entry.get("ok") and entry.get("message"):
            result = str(entry["message"])
        item = QTreeWidgetItem([
            time.strftime("%H:%M:%S", time.localtime(entry.get("when") or time.time())),
            f"{_label(str(entry.get('tool')))} ({entry.get('tool')})",
            f"{(entry.get('ms') or 0) / 1000:.1f} s",
            result,
        ])
        item.setToolTip(3, result)
        if not entry.get("ok"):
            for column in range(4):
                item.setForeground(column, Qt.GlobalColor.red)
        item.setData(0, Qt.ItemDataRole.UserRole, len(self.activity.entries) - 1)
        self.tree.addTopLevelItem(item)
        while self.tree.topLevelItemCount() > MAX_ENTRIES:
            self.tree.takeTopLevelItem(0)
        self.tree.scrollToItem(item)

    def _selected_entry(self) -> dict | None:
        item = self.tree.currentItem()
        if item is None:
            return None
        index = self.tree.indexOfTopLevelItem(item)
        offset = len(self.activity.entries) - self.tree.topLevelItemCount()
        position = offset + index
        if 0 <= position < len(self.activity.entries):
            return self.activity.entries[position]
        return None

    def _undo_selected(self) -> None:
        entry = self._selected_entry()
        if entry is None:
            QMessageBox.information(self, "Claude", "Choisis d'abord une ligne.")
            return
        steps = self.activity.steps_to_undo(entry)
        if steps is None:
            QMessageBox.information(self, "Claude", "Cette action est trop ancienne : "
                                    "l'historique d'annulation ne remonte plus jusque-là.")
            return
        if steps == 0:
            QMessageBox.information(self, "Claude", "Rien à annuler depuis cette action.")
            return
        answer = QMessageBox.question(
            self, "Annuler jusqu'ici",
            f"Annuler {steps} étape(s) pour revenir à l'état d'avant « "
            f"{_label(str(entry.get('tool')))} » ?\n\n(Ctrl+Y pour rétablir.)")
        if answer == QMessageBox.StandardButton.Yes:
            self.activity.undo_until(entry)

    def _copy(self) -> None:
        lines = []
        for entry in self.activity.entries:
            lines.append(f"{time.strftime('%H:%M:%S', time.localtime(entry.get('when') or 0))}\t"
                         f"{entry.get('tool')}\t{(entry.get('ms') or 0) / 1000:.1f} s\t"
                         + ("OK" if entry.get("ok") else f"REFUSÉ : {entry.get('error')}"))
        QGuiApplication.clipboard().setText("\n".join(lines))

    def _clear(self) -> None:
        self.activity.entries.clear()
        self.tree.clear()


# -- tâches de fond -------------------------------------------------------------------------


class ClaudeJobsBar(QWidget):
    """Barre d'état : tâche de fond de Claude en cours, progression, Annuler."""

    def __init__(self, link) -> None:
        super().__init__(link.window)
        self.link = link
        layout = QHBoxLayout(self)
        layout.setContentsMargins(4, 0, 4, 0)
        self.label = QLabel()
        self.bar = QProgressBar()
        self.bar.setFixedWidth(120)
        self.bar.setMaximumHeight(14)
        self.bar.setTextVisible(False)
        self.cancel = QPushButton("Annuler")
        self.cancel.setFlat(True)
        self.cancel.clicked.connect(self.cancel_all)
        layout.addWidget(self.label)
        layout.addWidget(self.bar)
        layout.addWidget(self.cancel)
        self.hide()
        self.timer = QTimer(self)
        self.timer.setInterval(700)
        self.timer.timeout.connect(self.refresh)
        self.timer.start()

    def running(self) -> list:
        editor = getattr(self.link.tools, "editor", None)
        jobs = getattr(editor, "jobs", None)
        if jobs is None:
            return []
        return [job for job in jobs.all() if job.status == "en_cours"]

    def refresh(self) -> None:
        jobs = self.running()
        if not jobs:
            self.hide()
            return
        job = jobs[0]
        more = f" (+{len(jobs) - 1})" if len(jobs) > 1 else ""
        text = job.label + (f" — {job.message}" if job.message else "")
        self.label.setText(f"Claude : {text[:70]}{more}")
        self.label.setToolTip("\n".join(f"{j.label} : {j.progress} %" for j in jobs))
        if job.progress:
            self.bar.setRange(0, 100)
            self.bar.setValue(int(job.progress))
        else:
            self.bar.setRange(0, 0)          # en cours, durée inconnue
        self.show()

    def cancel_all(self) -> int:
        count = 0
        for job in self.running():
            job.cancel.set()
            count += 1
            try:
                if job.kind == "sous_titres":
                    self.link.window.transcription_controller.cancel()
                if job.on_cancel is not None:
                    job.on_cancel()
            except Exception:  # noqa: BLE001
                pass
        self.refresh()
        return count


# -- crédits --------------------------------------------------------------------------------


def project_credit_rows(project) -> list[dict]:
    """Images et sons d'internet du projet (toutes séquences), avec leur crédit."""

    from cuvio.claude_connector.web_visuals import read_credit

    used = set()

    def walk(value) -> None:        # séquences fermées : données brutes
        if isinstance(value, dict):
            if isinstance(value.get("media_id"), str):
                used.add(value["media_id"])
            for item in value.values():
                walk(item)
        elif isinstance(value, list):
            for item in value:
                walk(item)

    for slot in getattr(project, "sequences", None) or []:
        if getattr(slot, "data", None):
            walk(slot.data)
    for clip in project.timeline.clips:
        used.add(clip.media_id)
    rows = []
    for media in project.media.values():
        credit = read_credit(media.source_path)
        if not credit:
            continue
        rows.append({"fichier": Path(media.source_path).name,
                     "titre": credit.get("title") or "", "auteur": credit.get("author") or "",
                     "licence": credit.get("license") or "", "source": credit.get("source") or "",
                     "lien": credit.get("page_url") or "",
                     "obligatoire": bool(credit.get("credit_required", True)),
                     "utilise": media.id in used,
                     "ligne": credit.get("credit_line") or ""})
    rows.sort(key=lambda r: (not r["utilise"], not r["obligatoire"], r["fichier"]))
    return rows


def credits_text(rows: list[dict]) -> str:
    lines = [row["ligne"] for row in rows if row["utilise"] and row["ligne"]]
    if not lines:
        return ""
    return "Crédits (images et sons libres) :\n" + "\n".join(lines)


def show_credits(window) -> QDialog:
    rows = project_credit_rows(window.controller.project)
    dialog = QDialog(window)
    dialog.setWindowTitle("Crédits du projet")
    layout = QVBoxLayout(dialog)
    if not rows:
        layout.addWidget(QLabel("Aucune image ni aucun son d'internet dans ce projet."))
    tree = QTreeWidget()
    tree.setHeaderLabels(["Fichier", "Auteur", "Licence", "Source", "Crédit", "Dans le montage"])
    tree.setRootIsDecorated(False)
    for row in rows:
        item = QTreeWidgetItem([row["fichier"], row["auteur"], row["licence"], row["source"],
                                "obligatoire" if row["obligatoire"] else "facultatif",
                                "oui" if row["utilise"] else "non"])
        item.setToolTip(0, row["lien"])
        tree.addTopLevelItem(item)
    tree.header().setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
    layout.addWidget(tree, 1)
    text = QPlainTextEdit(credits_text(rows))
    text.setReadOnly(True)
    text.setMaximumHeight(140)
    layout.addWidget(QLabel("À coller dans la description (médias utilisés seulement) :"))
    layout.addWidget(text)
    copy = QPushButton("Copier pour la description")
    copy.clicked.connect(lambda: QGuiApplication.clipboard().setText(text.toPlainText()))
    layout.addWidget(copy)
    dialog.resize(760, 440)
    dialog.show()
    window._claude_credits_dialog = dialog
    return dialog


# -- test des clés ------------------------------------------------------------------------


def check_banks(typed: dict, *, get_json=None) -> list[dict]:
    """Une vraie petite recherche par banque. ``typed`` : clés saisies (vides = clé
    enregistrée ou intégrée). Rend [{banque, ok, detail}]."""

    from cuvio.claude_connector import web_audio, web_visuals

    get_json = get_json or web_visuals.http_json
    keys = web_visuals.stored_keys()
    for name, value in typed.items():
        if str(value or "").strip():
            keys[name] = str(value).strip()
    results = []

    def run(bank: str, call) -> None:
        try:
            found = call()
            results.append({"banque": bank, "ok": True,
                            "detail": f"OK ({len(found)} résultat(s))"})
        except Exception as exc:  # noqa: BLE001
            results.append({"banque": bank, "ok": False, "detail": web_audio._error_detail(exc)
                            if not isinstance(exc, RuntimeError) else str(exc)})

    if keys.get("pexels"):
        run("Pexels", lambda: web_visuals.search_pexels(
            "nature", limit=1, kind="photo", orientation=None, key=keys["pexels"],
            get_json=get_json))
    else:
        results.append({"banque": "Pexels", "ok": None, "detail": "pas de clé (facultatif)"})
    if keys.get("pixabay"):
        run("Pixabay", lambda: web_visuals.search_pixabay(
            "nature", limit=3, kind="photo", orientation=None, key=keys["pixabay"],
            get_json=get_json))
    if keys.get("freesound") or web_visuals.DEFAULT_KEYS.get("freesound"):
        candidates = web_audio.freesound_keys(keys)
        run("Freesound", lambda: web_audio.search_freesound_any(
            "whoosh", keys=candidates, limit=1, kind="son", get_json=get_json))
    run("Openverse (images)", lambda: web_visuals.search_openverse(
        "nature", limit=1, orientation=None, get_json=get_json))
    run("Openverse (sons)", lambda: web_audio.search_openverse_audio(
        "whoosh", limit=1, kind="son", get_json=get_json))
    return results


def run_bank_test(context, typed: dict, label: QLabel) -> None:
    label.setText("Test en cours (quelques secondes)…")

    def work() -> None:
        results = check_banks(typed)

        def show() -> None:
            lines = []
            for row in results:
                mark = "✔" if row["ok"] else ("—" if row["ok"] is None else "✘")
                lines.append(f"{mark} <b>{row['banque']}</b> : {row['detail']}")
            label.setText("<br>".join(lines))

        _later(context, show)

    threading.Thread(target=work, name="claude-test-cles", daemon=True).start()


# -- sons en ligne --------------------------------------------------------------------------


class OnlineSoundsDialog(QDialog):
    """Chercher un son ou une musique libre, l'écouter (▶) et le poser à la tête
    de lecture. Mêmes règles de licence que pour Claude."""

    def __init__(self, link) -> None:
        super().__init__(link.window)
        self.link = link
        self.found: list = []
        self.player = None
        self.setWindowTitle("Sons et musiques en ligne")
        layout = QVBoxLayout(self)
        row = QHBoxLayout()
        self.query = QLineEdit()
        self.query.setPlaceholderText("en anglais : whoosh, crowd laugh, lofi chill…")
        self.kind = QComboBox()
        self.kind.addItems(["son", "musique"])
        search = QPushButton("Chercher")
        search.clicked.connect(self.search)
        self.query.returnPressed.connect(self.search)
        row.addWidget(self.query, 1)
        row.addWidget(self.kind)
        row.addWidget(search)
        layout.addLayout(row)
        self.tree = QTreeWidget()
        self.tree.setHeaderLabels(["Titre", "Durée", "Auteur", "Licence", "Source"])
        self.tree.setRootIsDecorated(False)
        self.tree.header().setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        self.tree.itemDoubleClicked.connect(lambda *_: self.play())
        layout.addWidget(self.tree, 1)
        self.status = QLabel("Freesound et Openverse : sons libres (pas de NC ni ND).")
        self.status.setWordWrap(True)
        layout.addWidget(self.status)
        buttons = QHBoxLayout()
        play = QPushButton("▶ Écouter")
        play.clicked.connect(self.play)
        stop = QPushButton("■")
        stop.clicked.connect(self.stop)
        add = QPushButton("Poser à la tête de lecture")
        add.clicked.connect(self.add)
        buttons.addWidget(play)
        buttons.addWidget(stop)
        buttons.addStretch(1)
        buttons.addWidget(add)
        layout.addLayout(buttons)
        self.resize(720, 420)

    @property
    def web_audio(self):
        return self.link.tools.web_audio

    def search(self) -> None:
        query = " ".join(self.query.text().split())
        if not query:
            return
        self.status.setText("Recherche…")
        self.tree.clear()

        def answer(reply: dict) -> None:
            def show() -> None:
                if not reply.get("ok"):
                    self.status.setText(str(reply.get("error") or "Rien trouvé."))
                    return
                data = reply.get("data") or {}
                rows = data.get("resultats") or []
                self.found = [self.web_audio.found.get(r.get("audio_id")) for r in rows]
                for sound in self.found:
                    if sound is None:
                        continue
                    self.tree.addTopLevelItem(QTreeWidgetItem([
                        sound.title, f"{sound.duration:.1f} s" if sound.duration else "?",
                        sound.author, sound.license, sound.source]))
                errors = data.get("banques_en_panne")
                self.status.setText(f"{len(rows)} résultat(s)."
                                    + (f" Banques en panne : {'; '.join(errors)}" if errors else ""))

            _later(self, show)

        try:
            self.web_audio.search_audio({"query": query, "kind": self.kind.currentText(),
                                         "limit": 15}, answer)
        except Exception as exc:  # noqa: BLE001
            self.status.setText(str(exc))

    def _current(self):
        item = self.tree.currentItem()
        if item is None:
            return None
        index = self.tree.indexOfTopLevelItem(item)
        return self.found[index] if 0 <= index < len(self.found) else None

    def play(self) -> None:
        sound = self._current()
        if sound is None:
            self.status.setText("Choisis d'abord un son.")
            return
        try:
            from PySide6.QtCore import QUrl
            from PySide6.QtMultimedia import QAudioOutput, QMediaPlayer
        except ImportError:
            self.status.setText("Écoute impossible sur ce PC (QtMultimedia absent).")
            return
        if self.player is None:
            self.player = QMediaPlayer(self)
            self.output = QAudioOutput(self)
            self.output.setVolume(0.8)
            self.player.setAudioOutput(self.output)
        self.player.setSource(QUrl(sound.download_url))
        self.player.play()
        self.status.setText(f"▶ {sound.title} — {sound.license}")

    def stop(self) -> None:
        if self.player is not None:
            self.player.stop()

    def add(self) -> None:
        sound = self._current()
        if sound is None:
            self.status.setText("Choisis d'abord un son.")
            return
        self.stop()
        controller = self.link.window.controller
        position = controller.playback.timeline_position_us / 1_000_000
        role = self.kind.currentText()
        self.status.setText("Téléchargement…")

        def done(reply: dict) -> None:
            def show() -> None:
                data = reply.get("data") or {}
                if not reply.get("ok") or data.get("etat") in ("echec", "annule"):
                    self.status.setText("Échec : " + str(reply.get("error") or data.get("message")))
                else:
                    self.status.setText("Posé. Crédit : " + str(
                        (data.get("resultat") or {}).get("credit") or sound.license))

            _later(self, show)

        try:
            self.web_audio.add_audio({"audio_id": sound.id, "as": role, "time": position},
                                     done)
        except Exception as exc:  # noqa: BLE001
            self.status.setText(str(exc))

    def closeEvent(self, event) -> None:  # noqa: N802
        self.stop()
        super().closeEvent(event)


__all__ = ["ClaudeActivity", "ClaudeJobsBar", "OnlineSoundsDialog", "credits_text",
           "project_credit_rows", "run_bank_test", "show_credits", "check_banks"]
