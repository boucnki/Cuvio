"""Registre de commandes de Cuvio (V0.14.0).

Une commande = un identifiant, un libellé, un groupe, des raccourcis, une icône,
ce qui la rend disponible (``enabled`` : ``None`` ou la raison pour laquelle elle
ne l'est pas) et ce qu'elle fait (``run``). Le registre est l'unique source des
menus, de la palette Ctrl+K, des infobulles grisées et, plus tard, du clic droit,
de la barre d'outils et du pilotage par Claude.

Ce module ne dépend pas de Qt : il se teste et se pilote sans fenêtre.
"""

from __future__ import annotations

import re
import unicodedata
from collections.abc import Callable
from dataclasses import dataclass, field

RECENT_LIMIT = 8

_MODIFIER_ORDER = ("ctrl", "alt", "shift", "meta")
_MODIFIER_ALIASES = {"control": "ctrl", "cmd": "meta", "command": "meta", "option": "alt"}


def normalize_shortcut(value: str) -> str:
    """« Shift+Ctrl+e » → « Ctrl+Shift+E » (clé de comparaison des conflits)."""

    text = str(value).replace(" ", "")
    if text.endswith("+"):
        # La touche « + » elle-même : « + » ou « Ctrl++ ».
        parts = [part for part in text[:-1].split("+") if part] + ["+"]
    else:
        parts = [part.strip() for part in text.split("+") if part.strip()]
    if not parts:
        return ""
    key = parts[-1]
    modifiers = {
        _MODIFIER_ALIASES.get(part.lower(), part.lower()) for part in parts[:-1]
    }
    ordered = [name.capitalize() for name in _MODIFIER_ORDER if name in modifiers]
    key = key.upper() if len(key) == 1 else key.capitalize()
    return "+".join([*ordered, key])


def fold(text: str) -> str:
    """Minuscules sans accents, pour chercher « annuler » comme « Annuler »."""

    decomposed = unicodedata.normalize("NFKD", str(text).casefold())
    return "".join(char for char in decomposed if not unicodedata.combining(char))


@dataclass
class Command:
    id: str
    label: str
    group: str
    run: Callable[[], object]
    shortcuts: tuple[str, ...] = ()
    icon: str = ""
    keywords: str = ""
    # Une phrase qui dit ce que fait la commande (Assistant, V0.14.2).
    description: str = ""
    # ``None`` : disponible ; sinon la raison, en une phrase (« Sélectionne d'abord un clip »).
    enabled: Callable[[], str | None] | None = None
    # Libellé qui change avec l'état (« Annuler Coupe »).
    dynamic_label: Callable[[], str] | None = None
    # Case à cocher : état courant.
    checked: Callable[[], bool] | None = None
    # Boutons radio qui s'excluent (même clé = même groupe) : ex. fréquences.
    exclusive: str = ""
    # Menu de la barre où la commande apparaît (« » = palette seulement), et
    # séparateur à placer avant elle.
    menu: str = ""
    separator_before: bool = False
    # Raccourci actif dans toute l'application (fenêtres filles comprises), sinon
    # seulement quand la fenêtre principale est active.
    application_wide: bool = False
    # Désactivée pendant que la fenêtre Sous-titres a la main sur le clavier.
    isolatable: bool = False
    # Contextes de clic droit (V0.14.1).
    contexts: tuple[str, ...] = ()
    # Aucune exécution automatique (ex. enregistrer) : pour le pilotage par Claude (V0.17).
    confirm: bool = False

    def current_label(self) -> str:
        if self.dynamic_label is not None:
            try:
                return str(self.dynamic_label()) or self.label
            except Exception:  # noqa: BLE001 - un libellé ne doit jamais casser un menu
                return self.label
        return self.label

    def reason(self) -> str | None:
        """Pourquoi la commande n'est pas disponible maintenant, ou ``None``."""

        if self.enabled is None:
            return None
        try:
            value = self.enabled()
        except Exception:  # noqa: BLE001
            return "Indisponible pour le moment."
        if value is None or value is True:
            return None
        if value is False:
            return "Indisponible pour le moment."
        return str(value) or "Indisponible pour le moment."

    @property
    def checkable(self) -> bool:
        return self.checked is not None

    def shortcut_text(self) -> str:
        return self.shortcuts[0] if self.shortcuts else ""


class CommandError(ValueError):
    pass


@dataclass(frozen=True)
class Submenu:
    """Sous-menu d'un menu contextuel : un libellé et ses entrées."""

    label: str
    items: tuple = ()


# Séparateur dans la disposition d'un menu contextuel.
SEPARATOR = None


@dataclass
class RunResult:
    ok: bool
    reason: str = ""


@dataclass
class CommandRegistry:
    commands: dict[str, Command] = field(default_factory=dict)
    recent: list[str] = field(default_factory=list)
    # Menus contextuels (clic droit) : nom → disposition (identifiants de commandes,
    # ``SEPARATOR`` et ``Submenu``). V0.14.1.
    contexts: dict[str, tuple] = field(default_factory=dict)
    # Raccourcis d'origine, relevés avant l'application des choix de l'utilisateur.
    default_shortcuts: dict[str, tuple[str, ...]] = field(default_factory=dict)

    # -- inscription ----------------------------------------------------------

    def register(self, command: Command) -> Command:
        if command.id in self.commands:
            raise CommandError(f"Commande déjà inscrite : {command.id}")
        self.commands[command.id] = command
        return command

    def add(self, id: str, label: str, group: str, run: Callable[[], object], **options) -> Command:
        shortcuts = options.pop("shortcuts", ())
        if isinstance(shortcuts, str):
            shortcuts = (shortcuts,)
        return self.register(Command(id, label, group, run, tuple(shortcuts), **options))

    def get(self, command_id: str) -> Command | None:
        return self.commands.get(command_id)

    def __contains__(self, command_id: object) -> bool:
        return command_id in self.commands

    def __iter__(self):
        return iter(self.commands.values())

    def __len__(self) -> int:
        return len(self.commands)

    # -- exécution --------------------------------------------------------------

    def run(self, command_id: str) -> RunResult:
        """Lance une commande si elle est disponible ; sinon dit pourquoi."""

        command = self.commands.get(command_id)
        if command is None:
            return RunResult(False, f"Commande inconnue : {command_id}")
        reason = command.reason()
        if reason:
            return RunResult(False, reason)
        command.run()
        self.touch(command_id)
        return RunResult(True)

    def touch(self, command_id: str) -> None:
        if command_id not in self.commands:
            return
        self.recent = [command_id, *[item for item in self.recent if item != command_id]]
        del self.recent[RECENT_LIMIT:]

    def set_recent(self, ids) -> None:
        self.recent = [item for item in dict.fromkeys(ids) if item in self.commands][:RECENT_LIMIT]

    # -- menus contextuels (V0.14.1) ---------------------------------------------

    def set_context(self, name: str, layout) -> None:
        """Déclare le menu clic droit ``name`` ; chaque commande citée sait ensuite
        dans quels contextes elle apparaît (``Command.contexts``)."""

        layout = tuple(layout)
        self.contexts[name] = layout
        for command_id in self.context_ids(name):
            command = self.commands.get(command_id)
            if command is None:
                raise CommandError(f"Menu « {name} » : commande inconnue {command_id}")
            if name not in command.contexts:
                command.contexts = (*command.contexts, name)

    def context_layout(self, name: str) -> tuple:
        return self.contexts.get(name, ())

    def context_ids(self, name: str) -> list[str]:
        """Toutes les commandes d'un menu contextuel, sous-menus compris."""

        found: list[str] = []

        def walk(items) -> None:
            for item in items:
                if isinstance(item, Submenu):
                    walk(item.items)
                elif isinstance(item, str):
                    found.append(item)

        walk(self.contexts.get(name, ()))
        return found

    # -- raccourcis personnalisés (V0.14.1) -----------------------------------------

    def remember_defaults(self) -> None:
        for command in self.commands.values():
            self.default_shortcuts.setdefault(command.id, tuple(command.shortcuts))

    def apply_shortcut_overrides(self, overrides: dict[str, list[str]]) -> None:
        """Remplace les raccourcis des commandes citées (liste vide = aucun)."""

        self.remember_defaults()
        for command_id, sequences in overrides.items():
            command = self.commands.get(command_id)
            if command is not None:
                command.shortcuts = tuple(dict.fromkeys(
                    normalize_shortcut(item) for item in sequences if normalize_shortcut(item)))

    def shortcut_owner(self, shortcut: str, *, ignore: str = "") -> Command | None:
        """La commande qui utilise déjà ``shortcut`` (hors ``ignore``), s'il y en a une."""

        key = normalize_shortcut(shortcut)
        if not key:
            return None
        for command in self.commands.values():
            if command.id != ignore and any(normalize_shortcut(s) == key for s in command.shortcuts):
                return command
        return None

    def shortcut_overrides(self) -> dict[str, list[str]]:
        """Ce qui diffère des raccourcis d'origine (à sauvegarder)."""

        changed: dict[str, list[str]] = {}
        for command in self.commands.values():
            default = tuple(normalize_shortcut(s) for s in self.default_shortcuts.get(command.id, command.shortcuts))
            current = tuple(normalize_shortcut(s) for s in command.shortcuts)
            if current != default:
                changed[command.id] = list(current)
        return changed

    # -- contrôles ----------------------------------------------------------------

    def shortcut_conflicts(self) -> dict[str, list[str]]:
        """Raccourci → commandes qui le revendiquent, s'il y en a plus d'une."""

        owners: dict[str, list[str]] = {}
        for command in self.commands.values():
            for shortcut in command.shortcuts:
                key = normalize_shortcut(shortcut)
                if key:
                    owners.setdefault(key, []).append(command.id)
        return {key: ids for key, ids in owners.items() if len(ids) > 1}

    # -- recherche ------------------------------------------------------------------

    def search(self, query: str, limit: int = 60) -> list[Command]:
        """Commandes qui répondent à ``query`` (floue, sans accents), les plus
        pertinentes en premier. Sans texte : les récentes, puis toutes par groupe."""

        tokens = [token for token in fold(query).split() if token]
        if not tokens:
            recent = [self.commands[item] for item in self.recent if item in self.commands]
            others = [c for c in self.commands.values() if c.id not in set(self.recent)]
            return (recent + others)[:limit]
        scored: list[tuple[float, int, Command]] = []
        for order, command in enumerate(self.commands.values()):
            total = 0.0
            for token in tokens:
                value = _token_score(token, command)
                if value <= 0:
                    total = 0.0
                    break
                total += value
            if total > 0:
                if command.id in self.recent:
                    total += 8.0 - self.recent.index(command.id) * 0.5
                scored.append((total, order, command))
        scored.sort(key=lambda item: (-item[0], item[1]))
        return [command for _score, _order, command in scored[:limit]]


def _token_score(token: str, command: Command) -> float:
    label = fold(command.current_label())
    words = re.split(r"[^a-z0-9]+", label)
    extra = fold(f"{command.group} {command.keywords}")
    if label == token:
        return 100.0
    if label.startswith(token):
        return 60.0
    if any(word.startswith(token) for word in words if word):
        return 45.0
    if token in label:
        return 30.0
    if token in extra:
        return 18.0
    if _is_subsequence(token, label) and len(token) >= 3:
        return 8.0
    return 0.0


def _is_subsequence(token: str, text: str) -> bool:
    position = 0
    for char in text:
        if position < len(token) and char == token[position]:
            position += 1
    return position == len(token)


__all__ = [
    "Command", "CommandError", "CommandRegistry", "RECENT_LIMIT", "RunResult", "SEPARATOR",
    "Submenu", "fold", "normalize_shortcut",
]
