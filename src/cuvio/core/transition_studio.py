from __future__ import annotations

"""Declarative transition recipes used by Transition Studio.

The renderer never evaluates text supplied by a recipe.  A recipe selects a
small, audited primitive and exposes bounded parameters.  This keeps imported
recipes editable and portable without turning a JSON file into arbitrary
FFmpeg command execution.
"""

from dataclasses import dataclass
import json
import os
from pathlib import Path
from typing import Any, Iterable


SCHEMA_VERSION = 1
STUDIO_RENDERERS = frozenset({"matte_reveal"})
STUDIO_MASKS = frozenset({"bites", "iris", "bands", "mouse_bites"})
STUDIO_SPRITES = frozenset({"mouse_nibble"})
PARAMETER_TYPES = frozenset({"number", "integer", "choice", "boolean"})


class TransitionStudioError(ValueError):
    pass


@dataclass(frozen=True, slots=True)
class StudioParameter:
    name: str
    label: str
    type: str
    default: Any
    minimum: float | None = None
    maximum: float | None = None
    choices: tuple[str, ...] = ()

    def normalize(self, value: Any) -> Any:
        if self.type == "boolean":
            return bool(value)
        if self.type == "choice":
            candidate = str(value)
            return candidate if candidate in self.choices else self.default
        try:
            number = int(value) if self.type == "integer" else float(value)
        except (TypeError, ValueError):
            number = self.default
        if self.minimum is not None:
            number = max(self.minimum, number)
        if self.maximum is not None:
            number = min(self.maximum, number)
        return int(number) if self.type == "integer" else float(number)


@dataclass(frozen=True, slots=True)
class StudioTransitionRecipe:
    id: str
    label: str
    description: str
    renderer: str
    mask: str
    default_duration_us: int
    parameters: tuple[StudioParameter, ...]
    program: dict[str, Any]
    source_path: Path

    @property
    def defaults(self) -> dict[str, Any]:
        return {parameter.name: parameter.default for parameter in self.parameters}

    def normalize_parameters(self, values: dict[str, Any] | None) -> dict[str, Any]:
        supplied = values if isinstance(values, dict) else {}
        return {
            parameter.name: parameter.normalize(
                supplied.get(parameter.name, parameter.default)
            )
            for parameter in self.parameters
        }


def bundled_transition_directory() -> Path:
    override = os.environ.get("CUVIO_TRANSITION_RECIPES")
    if override:
        return Path(override)
    return Path(__file__).resolve().parents[3] / "resources" / "transitions"


def user_transition_directory() -> Path:
    base = os.environ.get("LOCALAPPDATA")
    if base:
        return Path(base) / "Cuvio" / "Transitions"
    return Path.home() / ".cuvio" / "transitions"


class TransitionStudioRegistry:
    def __init__(self, directories: Iterable[Path] | None = None) -> None:
        self.directories = tuple(
            directories
            if directories is not None
            else (bundled_transition_directory(), user_transition_directory())
        )
        self._recipes: dict[str, StudioTransitionRecipe] = {}
        self._errors: list[str] = []
        self.reload()

    @property
    def errors(self) -> tuple[str, ...]:
        return tuple(self._errors)

    def reload(self) -> None:
        recipes: dict[str, StudioTransitionRecipe] = {}
        errors: list[str] = []
        for directory in self.directories:
            if not directory.is_dir():
                continue
            for path in sorted(directory.glob("*.cuttransition.json")):
                try:
                    recipe = load_transition_recipe(path)
                except (OSError, json.JSONDecodeError, TransitionStudioError) as exc:
                    errors.append(f"{path.name}: {exc}")
                    continue
                # Later directories intentionally override bundled recipes,
                # making a local variation possible without editing Cuvio.
                recipes[recipe.id] = recipe
        self._recipes = recipes
        self._errors = errors

    def get(self, kind: str) -> StudioTransitionRecipe | None:
        return self._recipes.get(str(kind))

    def ids(self) -> tuple[str, ...]:
        return tuple(self._recipes)

    def recipes(self) -> tuple[StudioTransitionRecipe, ...]:
        return tuple(self._recipes.values())


def load_transition_recipe(path: Path) -> StudioTransitionRecipe:
    data = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(data, dict):
        raise TransitionStudioError("la racine doit être un objet JSON")
    if int(data.get("schema_version", 0)) != SCHEMA_VERSION:
        raise TransitionStudioError("version de schéma incompatible")
    identifier = str(data.get("id", "")).strip()
    if not identifier.startswith("studio_") or not identifier.replace("_", "").isalnum():
        raise TransitionStudioError("l'identifiant doit commencer par studio_")
    renderer = str(data.get("renderer", ""))
    if renderer not in STUDIO_RENDERERS:
        raise TransitionStudioError("moteur de rendu non autorisé")
    program = data.get("program")
    if not isinstance(program, dict):
        raise TransitionStudioError("programme manquant")
    mask = str(program.get("mask", ""))
    if mask not in STUDIO_MASKS:
        raise TransitionStudioError("primitive de masque inconnue")
    sprite = str(program.get("sprite", "")).strip()
    if sprite and sprite not in STUDIO_SPRITES:
        raise TransitionStudioError("sprite inconnu")
    raw_parameters = data.get("parameters", [])
    if not isinstance(raw_parameters, list) or len(raw_parameters) > 16:
        raise TransitionStudioError("liste de paramètres invalide")
    parameters: list[StudioParameter] = []
    names: set[str] = set()
    for raw in raw_parameters:
        if not isinstance(raw, dict):
            raise TransitionStudioError("paramètre invalide")
        name = str(raw.get("name", "")).strip()
        value_type = str(raw.get("type", "number"))
        if (
            not name
            or not name.replace("_", "").isalnum()
            or name in names
            or value_type not in PARAMETER_TYPES
        ):
            raise TransitionStudioError("définition de paramètre invalide")
        choices = tuple(str(item) for item in raw.get("choices", ()))
        if value_type == "choice" and not choices:
            raise TransitionStudioError(f"{name}: choix manquants")
        parameter = StudioParameter(
            name=name,
            label=str(raw.get("label", name)),
            type=value_type,
            default=raw.get("default", False if value_type == "boolean" else 0),
            minimum=_optional_float(raw.get("minimum")),
            maximum=_optional_float(raw.get("maximum")),
            choices=choices,
        )
        parameter = StudioParameter(
            name=parameter.name,
            label=parameter.label,
            type=parameter.type,
            default=parameter.normalize(parameter.default),
            minimum=parameter.minimum,
            maximum=parameter.maximum,
            choices=parameter.choices,
        )
        names.add(name)
        parameters.append(parameter)
    duration_us = max(80_000, min(10_000_000, int(data.get("default_duration_us", 1_000_000))))
    return StudioTransitionRecipe(
        id=identifier,
        label=str(data.get("label", identifier)).strip() or identifier,
        description=str(data.get("description", "")).strip(),
        renderer=renderer,
        mask=mask,
        default_duration_us=duration_us,
        parameters=tuple(parameters),
        program=dict(program),
        source_path=path,
    )


def _optional_float(value: Any) -> float | None:
    if value is None:
        return None
    try:
        return float(value)
    except (TypeError, ValueError) as exc:
        raise TransitionStudioError("borne numérique invalide") from exc


TRANSITION_STUDIO = TransitionStudioRegistry()


def studio_recipe(kind: str) -> StudioTransitionRecipe | None:
    return TRANSITION_STUDIO.get(kind)


def studio_transition_ids() -> tuple[str, ...]:
    return TRANSITION_STUDIO.ids()


def is_studio_transition(kind: str) -> bool:
    return TRANSITION_STUDIO.get(kind) is not None


def studio_transition_label(kind: str) -> str:
    recipe = studio_recipe(kind)
    return recipe.label if recipe is not None else str(kind)


def normalize_studio_parameters(kind: str, values: dict[str, Any] | None) -> dict[str, Any]:
    recipe = studio_recipe(kind)
    return recipe.normalize_parameters(values) if recipe is not None else {}
