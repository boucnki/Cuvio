from __future__ import annotations

"""Small immutable render graph shared by preview and export.

The graph deliberately contains no FFmpeg syntax and no UI objects. A recipe is
compiled once, validated once, then can be executed by the C++ compositor, the
OpenCV native fallback or the deterministic reference backend.
"""

from dataclasses import dataclass, field
import hashlib
import json
import math
from typing import Any, Mapping


PROGRAM_SCHEMA_VERSION = 5
ALLOWED_NODE_KINDS = frozenset({
    "source_a",
    "source_b",
    "blend",
    "lens_blur",
    "motion_blur",
    "procedural_mask",
    "transform",
    "sprite",
    "particles",
    "shader",
    "color_grade",
    "light_gradient",
    "deformation",
    "solid_layer",
    "layer",
    "output",
})
ANIMATED_EASINGS = frozenset({"linear", "smooth", "ease_in", "ease_out", "overshoot", "back", "bounce"})
MASK_GENERATORS = frozenset({
    "linear", "circle", "iris", "bands", "bites", "mouse_bites", "noise",
    "sectors", "tiles", "luma_noise", "split_half", "radial_wipe",
    "panel_flip", "diagonal", "film_luma",
})
MOTION_BLUR_EFFECTS = frozenset({"directional", "zoom", "spin", "rotation"})
BORDER_MODES = frozenset({"stretch", "clamp", "mirror", "reflect"})
MOTION_DIRECTIONS = frozenset({"left", "right", "up", "down"})
BLEND_MODES = frozenset({"normal", "multiply", "screen", "add", "overlay"})
SHADER_EFFECTS = frozenset({"chromatic_split", "grayscale", "vignette_glow", "bloom"})
DEFORMATION_EFFECTS = frozenset({"spiral", "wave", "ripple"})
LIGHT_STYLES = frozenset({"linear", "leak", "flare", "burn"})
_NODE_INPUT_COUNTS: dict[str, frozenset[int]] = {
    "source_a": frozenset({0}),
    "source_b": frozenset({0}),
    "solid_layer": frozenset({0}),
    "procedural_mask": frozenset({0}),
    "light_gradient": frozenset({0}),
    "blend": frozenset({2, 3}),
    "layer": frozenset({2, 3}),
    "lens_blur": frozenset({1}),
    "motion_blur": frozenset({1}),
    "transform": frozenset({1}),
    "sprite": frozenset({1}),
    "particles": frozenset({1}),
    "shader": frozenset({1}),
    "color_grade": frozenset({1}),
    "deformation": frozenset({1}),
    "output": frozenset({1}),
}


def _json_value(value: Any) -> Any:
    if isinstance(value, Mapping):
        return {str(key): _json_value(item) for key, item in sorted(value.items())}
    if isinstance(value, (list, tuple)):
        return [_json_value(item) for item in value]
    if isinstance(value, float) and not math.isfinite(value):
        raise TypeError("Les paramètres numériques doivent être finis.")
    if isinstance(value, (str, int, float, bool)) or value is None:
        return value
    raise TypeError(f"Paramètre de transition non sérialisable : {type(value).__name__}")


def _validate_animated_parameter(value: Any) -> None:
    if not isinstance(value, Mapping) or "values" not in value:
        return
    values = value.get("values")
    if not isinstance(values, (list, tuple)) or not 1 <= len(values) <= 16:
        raise ValueError("Une courbe animée doit contenir de 1 à 16 valeurs.")
    try:
        tuple(float(item) for item in values)
    except (TypeError, ValueError) as exc:
        raise ValueError("Les valeurs d’une courbe animée doivent être numériques.") from exc
    easing = value.get("easing", "smooth")
    easings = easing if isinstance(easing, (list, tuple)) else (easing,)
    if not easings or any(str(item) not in ANIMATED_EASINGS for item in easings):
        raise ValueError("Courbe d’animation inconnue.")
    try:
        float(value.get("strength", 1.70158))
    except (TypeError, ValueError) as exc:
        raise ValueError("Force de dépassement invalide.") from exc
    try:
        speed = float(value.get("speed", 1.0))
    except (TypeError, ValueError) as exc:
        raise ValueError("Vitesse de courbe invalide.") from exc
    if not math.isfinite(speed) or not 0.1 <= speed <= 4.0:
        raise ValueError("La vitesse de courbe doit être comprise entre 0,1 et 4.")


@dataclass(frozen=True, slots=True)
class TransitionNode:
    id: str
    kind: str
    inputs: tuple[str, ...] = ()
    parameters: Mapping[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "kind": self.kind,
            "inputs": list(self.inputs),
            "parameters": _json_value(self.parameters),
        }


@dataclass(frozen=True, slots=True)
class TransitionProgram:
    transition_kind: str
    width: int
    height: int
    nodes: tuple[TransitionNode, ...]
    output_node: str
    random_seed: int = 0
    schema_version: int = PROGRAM_SCHEMA_VERSION
    _canonical_json_cache: str = field(init=False, repr=False, compare=False, default="")
    _fingerprint_cache: str = field(init=False, repr=False, compare=False, default="")
    _uses_creative_graph_cache: bool = field(init=False, repr=False, compare=False, default=False)
    _validated: bool = field(init=False, repr=False, compare=False, default=False)

    def __post_init__(self) -> None:
        # Transition programs are immutable render plans. Validate and serialize
        # once when the program is created instead of re-walking the graph on
        # every rendered frame/cache lookup.
        self._validate_uncached()
        payload = self._to_dict_unchecked()
        canonical = json.dumps(
            payload, ensure_ascii=False, sort_keys=True, separators=(",", ":")
        )
        object.__setattr__(self, "_canonical_json_cache", canonical)
        object.__setattr__(
            self, "_fingerprint_cache",
            hashlib.sha256(canonical.encode("utf-8")).hexdigest(),
        )
        object.__setattr__(
            self, "_uses_creative_graph_cache",
            any(
                node.kind in {
                    "procedural_mask", "lens_blur", "transform", "sprite",
                    "particles", "shader", "deformation", "solid_layer",
                    "layer", "motion_blur", "color_grade", "light_gradient",
                }
                for node in self.nodes
            ),
        )
        object.__setattr__(self, "_validated", True)

    def _validate_uncached(self) -> None:
        if self.schema_version != PROGRAM_SCHEMA_VERSION:
            raise ValueError("Version de programme de transition incompatible.")
        if self.width <= 0 or self.height <= 0:
            raise ValueError("La taille du compositeur doit être positive.")
        if len(self.nodes) > 128:
            raise ValueError("Le programme de transition contient trop de nœuds.")
        known: set[str] = set()
        output_count = 0
        for node in self.nodes:
            if not node.id or node.id in known:
                raise ValueError("Chaque nœud de transition doit avoir un identifiant unique.")
            if node.kind not in ALLOWED_NODE_KINDS:
                raise ValueError(f"Nœud de transition inconnu : {node.kind}")
            allowed_counts = _NODE_INPUT_COUNTS.get(node.kind)
            if allowed_counts is not None and len(node.inputs) not in allowed_counts:
                expected = "/".join(str(value) for value in sorted(allowed_counts))
                raise ValueError(
                    f"Le nœud {node.id} ({node.kind}) exige {expected} entrée(s), "
                    f"{len(node.inputs)} reçue(s)."
                )
            missing = [item for item in node.inputs if item not in known]
            if missing:
                raise ValueError(
                    f"Le nœud {node.id} référence une entrée absente ou future : {missing[0]}"
                )
            _json_value(node.parameters)
            for value in node.parameters.values():
                _validate_animated_parameter(value)
            if node.kind == "procedural_mask" and str(node.parameters.get("generator", "linear")) not in MASK_GENERATORS:
                raise ValueError("Générateur de masque inconnu.")
            if node.kind == "motion_blur" and str(node.parameters.get("effect", "directional")) not in MOTION_BLUR_EFFECTS:
                raise ValueError("Type de flou de mouvement inconnu.")
            if node.kind in {"blend", "layer", "sprite"}:
                mode = str(node.parameters.get("mode", node.parameters.get("blend_mode", "normal")))
                if mode not in BLEND_MODES:
                    raise ValueError(f"Mode de fusion inconnu : {mode}")
            if node.kind == "shader" and str(node.parameters.get("effect", "vignette_glow")) not in SHADER_EFFECTS:
                raise ValueError("Shader créatif inconnu.")
            if node.kind == "deformation" and str(node.parameters.get("effect", "ripple")) not in DEFORMATION_EFFECTS:
                raise ValueError("Déformation créative inconnue.")
            if node.kind == "light_gradient" and str(node.parameters.get("style", "linear")) not in LIGHT_STYLES:
                raise ValueError("Style lumineux inconnu.")
            if node.kind in {"transform", "motion_blur"} and str(node.parameters.get("border", "stretch")) not in BORDER_MODES:
                raise ValueError("Mode de bord inconnu.")
            if node.kind in {"transform", "motion_blur"} and "direction" in node.parameters:
                if str(node.parameters["direction"]) not in MOTION_DIRECTIONS:
                    raise ValueError("Direction de mouvement inconnue.")
            if node.kind == "output":
                output_count += 1
            known.add(node.id)
        if self.output_node not in known:
            raise ValueError("La sortie du programme de transition est introuvable.")
        if output_count != 1:
            raise ValueError("Le programme de transition doit contenir exactement un nœud output.")
        output_node = next(node for node in self.nodes if node.id == self.output_node)
        if output_node.kind != "output":
            raise ValueError("La sortie du programme doit pointer vers un nœud output.")

    def validate(self) -> None:
        if self._validated:
            return
        self._validate_uncached()

    def _to_dict_unchecked(self) -> dict[str, Any]:
        return {
            "schema_version": self.schema_version,
            "transition_kind": self.transition_kind,
            "width": self.width,
            "height": self.height,
            "random_seed": self.random_seed,
            "nodes": [node.to_dict() for node in self.nodes],
            "output_node": self.output_node,
        }

    def to_dict(self) -> dict[str, Any]:
        return self._to_dict_unchecked()

    def canonical_json(self) -> str:
        return self._canonical_json_cache

    @property
    def fingerprint(self) -> str:
        return self._fingerprint_cache

    @property
    def uses_creative_graph(self) -> bool:
        return self._uses_creative_graph_cache


class TransitionProgramBuilder:
    """Safe fluent builder used by bundled recipes and, next, packages."""

    def __init__(
        self, transition_kind: str, width: int, height: int, *, random_seed: int = 0
    ) -> None:
        self.transition_kind = str(transition_kind)
        self.width = int(width)
        self.height = int(height)
        self.random_seed = int(random_seed) & 0xFFFFFFFF
        self._nodes: list[TransitionNode] = []

    def node(
        self,
        node_id: str,
        kind: str,
        *inputs: str,
        **parameters: Any,
    ) -> "TransitionProgramBuilder":
        self._nodes.append(
            TransitionNode(str(node_id), str(kind), tuple(map(str, inputs)), parameters)
        )
        return self

    def build(self, output_node: str) -> TransitionProgram:
        program = TransitionProgram(
            transition_kind=self.transition_kind,
            width=self.width,
            height=self.height,
            nodes=tuple(self._nodes),
            output_node=str(output_node),
            random_seed=self.random_seed,
        )
        program.validate()
        return program


def compile_transition_program(
    transition_kind: str,
    width: int,
    height: int,
    *,
    parameters: Mapping[str, Any] | None = None,
    random_seed: int = 0,
) -> TransitionProgram:
    """Compile an authored transition to the renderer-neutral V2 graph."""

    kind = str(transition_kind)
    values = dict(parameters or {})
    source_a = TransitionNode("a", "source_a")
    source_b = TransitionNode("b", "source_b")
    if kind == "lens_blur":
        maximum = max(1, min(96, int(values.get("blur_radius", 22))))
        nodes = (
            source_a,
            source_b,
            TransitionNode("blur_a", "lens_blur", ("a",), {"radius": maximum}),
            TransitionNode("blur_b", "lens_blur", ("b",), {"radius": maximum}),
            TransitionNode(
                "mix", "blend", ("blur_a", "blur_b"),
                {"curve": "smootherstep", "exact_endpoints": True},
            ),
            TransitionNode("out", "output", ("mix",)),
        )
    elif kind == "studio_mouse_bite":
        nodes = (
            source_a,
            source_b,
            TransitionNode(
                "bites", "procedural_mask", (),
                {"generator": "mouse_bites", "feather": 0.012},
            ),
            TransitionNode(
                "mix", "blend", ("a", "b", "bites"),
                {"curve": "linear", "exact_endpoints": True},
            ),
            TransitionNode(
                "mouse", "sprite", ("mix",),
                {"asset": "mouse_nibble", "path": "bite_edge"},
            ),
            TransitionNode("out", "output", ("mouse",)),
        )
    else:
        # The adapter is intentional during the staged migration. It gives
        # preview and export one stable program identity without claiming an
        # effect is native before its node implementation exists.
        nodes = (
            source_a,
            source_b,
            TransitionNode(
                "mix", "blend", ("a", "b"),
                {"curve": "smootherstep", "exact_endpoints": True},
            ),
            TransitionNode("out", "output", ("mix",)),
        )
    program = TransitionProgram(
        transition_kind=kind,
        width=int(width),
        height=int(height),
        nodes=nodes,
        output_node="out",
        random_seed=int(random_seed) & 0xFFFFFFFF,
    )
    program.validate()
    return program
