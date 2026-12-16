"""Le registre de commandes branché sur Qt (V0.14.0).

``CommandCenter`` crée une ``QAction`` par commande (raccourcis, case à cocher,
infobulle qui dit pourquoi une commande est grisée), construit les menus de la
barre depuis le registre et garde l'état à jour. Rien n'est inscrit ailleurs :
toute action de la fenêtre vient du registre.
"""

from __future__ import annotations

import json

from PySide6.QtCore import QEvent, QObject, QSettings, Qt, QTimer, Signal
from PySide6.QtGui import QAction, QActionGroup, QKeySequence
from PySide6.QtWidgets import (
    QAbstractItemView, QAbstractSpinBox, QApplication, QComboBox, QMenu, QMenuBar,
    QPlainTextEdit, QTextEdit, QWidget,
)

from cuvio.core.commands import (
    Command, CommandRegistry, RunResult, Submenu, normalize_shortcut,
)

MENU_ORDER = ("Fichier", "Édition", "Montage", "Séquence", "Affichage", "Sous-titres", "Diagnostic", "Claude", "Aide")
_RECENT_KEY = "commands/recent"
_SHORTCUTS_KEY = "commands/shortcuts"


class _ShortcutGuard(QObject):
    """Haut / Bas / Début / Fin servent aussi à parcourir une liste, changer un
    nombre ou une liste déroulante : quand un tel champ a le clavier, la touche lui
    appartient et ne déclenche pas la commande de montage (V0.14.1)."""

    _KEYS = {
        Qt.Key.Key_Up, Qt.Key.Key_Down, Qt.Key.Key_Home, Qt.Key.Key_End,
        Qt.Key.Key_PageUp, Qt.Key.Key_PageDown,
    }
    _WIDGETS = (QAbstractItemView, QAbstractSpinBox, QComboBox, QTextEdit, QPlainTextEdit)

    def eventFilter(self, watched, event) -> bool:  # noqa: D401 - Qt
        if event.type() == QEvent.Type.ShortcutOverride and event.key() in self._KEYS:
            modifiers = event.modifiers() & ~Qt.KeyboardModifier.KeypadModifier
            allowed = Qt.KeyboardModifier.NoModifier | Qt.KeyboardModifier.ShiftModifier
            if not (modifiers & ~allowed) and isinstance(watched, self._WIDGETS):
                event.accept()
                return True
        return False


class CommandCenter(QObject):
    # Message à montrer (barre d'état) : raison d'une commande indisponible.
    messageRequested = Signal(str)
    # Une commande vient de partir (id).
    commandRun = Signal(str)
    # Les états (activé, libellé, coché) viennent d'être recalculés.
    refreshed = Signal()

    def __init__(self, window: QWidget, registry: CommandRegistry | None = None) -> None:
        super().__init__(window)
        self.window = window
        self.registry = registry if registry is not None else CommandRegistry()
        self._actions: dict[str, QAction] = {}
        self._groups: dict[str, QActionGroup] = {}
        self._isolated = False
        self._refresh_pending = False
        self._timer = QTimer(self)
        self._timer.setInterval(400)
        self._timer.timeout.connect(self.refresh)
        self._guard = _ShortcutGuard(self)
        app = QApplication.instance()
        if app is not None:
            app.installEventFilter(self._guard)

    # -- construction ------------------------------------------------------------

    def build(self) -> None:
        """Une ``QAction`` par commande, ajoutée à la fenêtre (raccourcis actifs
        même sans menu)."""

        self._load_recent()
        # V0.14.1 : les raccourcis choisis par l'utilisateur remplacent ceux d'origine.
        self.registry.remember_defaults()
        self.registry.apply_shortcut_overrides(self._load_overrides())
        for command in self.registry:
            if command.id in self._actions:
                continue
            action = QAction(command.label, self.window)
            if command.shortcuts:
                action.setShortcuts([QKeySequence(item) for item in command.shortcuts])
                action.setShortcutContext(
                    Qt.ShortcutContext.ApplicationShortcut
                    if command.application_wide else Qt.ShortcutContext.WindowShortcut
                )
            # Une touche maintenue ne relance pas la commande (Espace : lecture / pause).
            action.setAutoRepeat(False)
            if command.checkable:
                action.setCheckable(True)
                if command.exclusive:
                    group = self._groups.get(command.exclusive)
                    if group is None:
                        group = QActionGroup(self.window)
                        group.setExclusive(True)
                        self._groups[command.exclusive] = group
                    action.setActionGroup(group)
            action.triggered.connect(lambda _checked=False, cid=command.id: self.trigger(cid))
            self.window.addAction(action)
            self._actions[command.id] = action
        self.refresh()
        self._timer.start()

    def action(self, command_id: str) -> QAction:
        return self._actions[command_id]

    def actions(self) -> dict[str, QAction]:
        return dict(self._actions)

    def build_menus(self, menubar: QMenuBar, order: tuple[str, ...] = MENU_ORDER) -> dict[str, QMenu]:
        """Les menus de la fenêtre. V0.14.6 : ``menu="Montage/Marqueurs"`` range
        la commande dans un sous-menu (créé à la première commande)."""

        menus: dict[str, QMenu] = {}
        for name in order:
            members = [
                command for command in self.registry
                if command.menu and command.menu.split("/")[0] == name
            ]
            if not members:
                continue
            menu = menubar.addMenu(name)
            menu.setToolTipsVisible(True)
            menu.aboutToShow.connect(self.refresh)
            menus[name] = menu
            for command in members:
                target = menu
                parts = command.menu.split("/")
                for depth in range(1, len(parts)):
                    path = "/".join(parts[: depth + 1])
                    sub = menus.get(path)
                    if sub is None:
                        sub = QMenu(parts[depth], target)
                        sub.setToolTipsVisible(True)
                        sub.aboutToShow.connect(self.refresh)
                        if target.actions() and command.separator_before:
                            target.addSeparator()
                        target.addMenu(sub)
                        menus[path] = sub
                    target = sub
                if command.separator_before and target.actions() and len(parts) == 1:
                    target.addSeparator()
                elif command.separator_before and target.actions() and target is not menu:
                    target.addSeparator()
                target.addAction(self._actions[command.id])
        return menus

    # -- état ------------------------------------------------------------------------

    def set_isolated(self, isolated: bool) -> None:
        """La fenêtre Sous-titres garde le clavier : les commandes d'édition de la
        timeline sont grisées le temps qu'elle est ouverte."""

        if self._isolated == bool(isolated):
            return
        self._isolated = bool(isolated)
        self.refresh()

    @property
    def isolated(self) -> bool:
        return self._isolated

    def request_refresh(self) -> None:
        """Remet les états à jour juste après l'événement en cours (regroupe les
        demandes)."""

        if self._refresh_pending:
            return
        self._refresh_pending = True
        QTimer.singleShot(0, self._deferred_refresh)

    def _deferred_refresh(self) -> None:
        self._refresh_pending = False
        self.refresh()

    def availability(self, command: Command) -> str | None:
        """La raison pour laquelle ``command`` est indisponible, ou ``None``."""

        if self._isolated and command.isolatable:
            return "La fenêtre Sous-titres est ouverte : ferme-la pour utiliser cette commande."
        return command.reason()

    def refresh(self) -> None:
        for command in self.registry:
            action = self._actions.get(command.id)
            if action is None:
                continue
            reason = self.availability(command)
            label = command.current_label()
            if action.text() != label:
                action.setText(label)
            enabled = reason is None
            if action.isEnabled() != enabled:
                action.setEnabled(enabled)
            if command.checked is not None:
                try:
                    state = bool(command.checked())
                except Exception:  # noqa: BLE001
                    state = action.isChecked()
                if action.isChecked() != state:
                    action.blockSignals(True)
                    action.setChecked(state)
                    action.blockSignals(False)
            shortcut = command.shortcut_text()
            tip = label + (f" ({shortcut})" if shortcut else "")
            if reason:
                tip = f"{label} — {reason}"
            if action.toolTip() != tip:
                action.setToolTip(tip)
                action.setStatusTip(reason or "")
        self.refreshed.emit()

    # -- exécution ------------------------------------------------------------------------

    def trigger(self, command_id: str) -> RunResult:
        command = self.registry.get(command_id)
        if command is None:
            return RunResult(False, f"Commande inconnue : {command_id}")
        reason = self.availability(command)
        if reason:
            self.messageRequested.emit(f"{command.current_label()} : {reason}")
            self.refresh()
            return RunResult(False, reason)
        command.run()
        self.registry.touch(command_id)
        self._save_recent()
        self.commandRun.emit(command_id)
        self.request_refresh()
        return RunResult(True)

    # -- menus contextuels (V0.14.1) --------------------------------------------------------

    def context_menu(self, name: str, parent: QWidget | None = None,
                     overrides: dict | None = None) -> QMenu | None:
        """Le menu clic droit ``name`` lu depuis le registre : mêmes actions que les
        menus (même état grisé, mêmes raccourcis). ``overrides`` remplace l'exécution
        de certaines commandes (ex. arrêt sur image au point cliqué)."""

        layout = self.registry.context_layout(name)
        if not layout:
            return None
        self.refresh()
        menu = QMenu(parent or self.window)
        menu.setToolTipsVisible(True)
        self._fill_menu(menu, layout, overrides or {})
        self._trim_separators(menu)
        return menu if menu.actions() else None

    def show_menu(self, menu: QMenu, global_pos) -> None:
        """Affiche un menu clic droit (bloque jusqu'au choix) puis le libère."""

        menu.exec(global_pos)
        menu.deleteLater()

    def _fill_menu(self, menu: QMenu, layout, overrides: dict) -> None:
        for item in layout:
            if item is None:
                if menu.actions() and not menu.actions()[-1].isSeparator():
                    menu.addSeparator()
            elif isinstance(item, Submenu):
                sub = QMenu(item.label, menu)
                sub.setToolTipsVisible(True)
                self._fill_menu(sub, item.items, overrides)
                self._trim_separators(sub)
                if sub.actions():
                    sub_action = menu.addMenu(sub)
                    sub_action.setEnabled(any(a.isEnabled() for a in sub.actions()))
            elif item in self._actions:
                action = self._actions[item]
                if item in overrides:
                    action = self._override_action(menu, item, action, overrides[item])
                menu.addAction(action)

    def _override_action(self, menu: QMenu, command_id: str, base, run):
        command = self.registry.get(command_id)
        shortcut = command.shortcut_text() if command is not None else ""
        action = QAction(base.text() + (f"\t{shortcut}" if shortcut else ""), menu)
        action.setEnabled(base.isEnabled())
        action.setToolTip(base.toolTip())
        action.triggered.connect(lambda _checked=False: run())
        return action

    @staticmethod
    def _trim_separators(menu: QMenu) -> None:
        actions = menu.actions()
        while actions and actions[-1].isSeparator():
            menu.removeAction(actions.pop())
        while actions and actions[0].isSeparator():
            menu.removeAction(actions.pop(0))

    # -- raccourcis personnalisés (V0.14.1) ------------------------------------------------

    def settings(self) -> QSettings:
        return QSettings()

    def _load_overrides(self) -> dict[str, list[str]]:
        try:
            raw = self.settings().value(_SHORTCUTS_KEY, "")
            data = json.loads(str(raw)) if raw else {}
        except Exception:  # noqa: BLE001 - un réglage abîmé ne doit pas bloquer le démarrage
            return {}
        if not isinstance(data, dict):
            return {}
        known = self.registry.commands
        return {
            str(key): [str(item) for item in value]
            for key, value in data.items()
            if key in known and isinstance(value, list)
        }

    def _save_overrides(self) -> None:
        try:
            changed = self.registry.shortcut_overrides()
            store = self.settings()
            if changed:
                store.setValue(_SHORTCUTS_KEY, json.dumps(changed, ensure_ascii=False))
            else:
                store.remove(_SHORTCUTS_KEY)
        except Exception:  # noqa: BLE001
            pass

    def set_shortcuts(self, command_id: str, sequences: list[str], *, save: bool = True) -> None:
        """Change les raccourcis d'une commande (liste vide = aucun) et le mémorise."""

        command = self.registry.get(command_id)
        if command is None:
            return
        self.registry.remember_defaults()
        cleaned = list(dict.fromkeys(
            normalize_shortcut(item) for item in sequences if normalize_shortcut(item)))
        command.shortcuts = tuple(cleaned)
        action = self._actions.get(command_id)
        if action is not None:
            action.setShortcuts([QKeySequence(item) for item in cleaned])
            action.setShortcutContext(
                Qt.ShortcutContext.ApplicationShortcut
                if command.application_wide else Qt.ShortcutContext.WindowShortcut)
        self.refresh()
        if save:
            self._save_overrides()

    def assign_shortcuts(
        self, command_id: str, sequences: list[str], *, replace: bool = False
    ) -> list[tuple[str, str]]:
        """Donne ``sequences`` à la commande. Si une autre commande en a déjà une,
        rien ne change et la liste (raccourci, libellé de l'autre commande) est
        renvoyée ; avec ``replace=True`` elle la perd au profit de celle-ci."""

        command = self.registry.get(command_id)
        if command is None:
            return []
        cleaned = list(dict.fromkeys(
            normalize_shortcut(item) for item in sequences if normalize_shortcut(item)))
        conflicts: list[tuple[str, str, Command]] = []
        for shortcut in cleaned:
            owner = self.registry.shortcut_owner(shortcut, ignore=command_id)
            if owner is not None:
                conflicts.append((shortcut, owner.label, owner))
        if conflicts and not replace:
            return [(shortcut, label) for shortcut, label, _owner in conflicts]
        for shortcut, _label, owner in conflicts:
            key = normalize_shortcut(shortcut)
            self.set_shortcuts(
                owner.id,
                [s for s in owner.shortcuts if normalize_shortcut(s) != key],
                save=False,
            )
        self.set_shortcuts(command_id, cleaned)
        return []

    def reset_shortcuts(self, command_id: str | None = None) -> None:
        """Rétablit les raccourcis d'origine d'une commande, ou de toutes."""

        self.registry.remember_defaults()
        ids = [command_id] if command_id else list(self.registry.commands)
        for item in ids:
            self.set_shortcuts(item, list(self.registry.default_shortcuts.get(item, ())), save=False)
        self._save_overrides()

    # -- récentes ---------------------------------------------------------------------------

    def _load_recent(self) -> None:
        try:
            value = self.settings().value(_RECENT_KEY, [])
            ids = [str(item) for item in (value if isinstance(value, list) else [value]) if item]
        except Exception:  # noqa: BLE001
            ids = []
        self.registry.set_recent(ids)

    def _save_recent(self) -> None:
        try:
            self.settings().setValue(_RECENT_KEY, list(self.registry.recent))
        except Exception:  # noqa: BLE001
            pass


__all__ = ["CommandCenter", "MENU_ORDER"]
