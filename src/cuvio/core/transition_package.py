from __future__ import annotations

"""Safe, data-only ``.cuttransition`` packages for the V2 compositor.

A package is a ZIP archive containing one ``manifest.json`` and optional
assets.  It never contains Python, FFmpeg expressions or native libraries.
The manifest is compiled to the renderer-neutral TransitionProgram graph.
"""

from dataclasses import dataclass
import json
import os
from pathlib import Path, PurePosixPath
import re
import shutil
import stat
import tempfile
import threading
from typing import Any, Iterable, Mapping
import zipfile

from cuvio.engines.transition_runtime.creative_compositor import RgbaAsset
from cuvio.engines.transition_runtime.program import (
    ALLOWED_NODE_KINDS, PROGRAM_SCHEMA_VERSION, TransitionNode,
    TransitionProgram,
)
from cuvio import __version__ as CUVIO_VERSION


PACKAGE_SCHEMA_VERSION = 1
MAX_PACKAGE_BYTES = 64 * 1024 * 1024
MAX_MANIFEST_BYTES = 512 * 1024
MAX_ARCHIVE_MEMBERS = 256
MAX_UNCOMPRESSED_BYTES = 128 * 1024 * 1024
MAX_PARAMETERS = 48
PARAMETER_TYPES = frozenset({"number", "integer", "choice", "boolean", "color"})
ASSET_FORMATS = frozenset({"rgba8"})
IDENTIFIER = re.compile(r"^[a-z][a-z0-9_]{2,63}$")
VERSION = re.compile(r"^\d+(?:\.\d+){2,3}(?:[-+][0-9A-Za-z.-]+)?$")

_ASSET_CACHE_LOCK = threading.RLock()
_ASSET_CACHE: dict[Path, tuple[tuple[int, int, int], dict[str, RgbaAsset]]] = {}

def _package_signature(path: Path) -> tuple[int, int, int]:
    stat_value = path.stat()
    return (int(stat_value.st_size), int(stat_value.st_mtime_ns), int(stat_value.st_ctime_ns))


class TransitionPackageError(ValueError):
    pass


@dataclass(frozen=True, slots=True)
class PackageParameter:
    name: str
    label: str
    type: str
    default: Any
    minimum: float | None = None
    maximum: float | None = None
    step: float | None = None
    unit: str = ""
    choices: tuple[tuple[str, str], ...] = ()

    def normalize(self, value: Any) -> Any:
        if self.type == "boolean":
            return bool(value)
        if self.type == "choice":
            allowed = {stored for stored, _label in self.choices}
            candidate = str(value)
            return candidate if candidate in allowed else self.default
        if self.type == "color":
            candidate = str(value).strip()
            return candidate if re.fullmatch(r"#[0-9A-Fa-f]{6}(?:[0-9A-Fa-f]{2})?", candidate) else self.default
        try:
            result = int(value) if self.type == "integer" else float(value)
        except (TypeError, ValueError):
            result = self.default
        if self.minimum is not None:
            result = max(self.minimum, result)
        if self.maximum is not None:
            result = min(self.maximum, result)
        return int(result) if self.type == "integer" else float(result)


@dataclass(frozen=True, slots=True)
class PackageAsset:
    name: str
    path: str
    format: str
    width: int
    height: int


@dataclass(frozen=True, slots=True)
class TransitionPackage:
    id: str
    label: str
    description: str
    family: str
    author: str
    version: str
    min_cutdeck_version: str
    default_duration_us: int
    duration_editable: bool
    alignments: tuple[str, ...]
    default_alignment: str
    parameters: tuple[PackageParameter, ...]
    assets: tuple[PackageAsset, ...]
    graph_nodes: tuple[dict[str, Any], ...]
    output_node: str
    source_path: Path

    @property
    def defaults(self) -> dict[str, Any]:
        return {item.name: item.default for item in self.parameters}

    def normalize_parameters(self, values: Mapping[str, Any] | None) -> dict[str, Any]:
        supplied = values if isinstance(values, Mapping) else {}
        return {
            item.name: item.normalize(supplied.get(item.name, item.default))
            for item in self.parameters
        }

    def compile(
        self, width: int, height: int, *, parameters: Mapping[str, Any] | None = None,
        random_seed: int = 0,
    ) -> TransitionProgram:
        values = self.normalize_parameters(parameters)
        nodes: list[TransitionNode] = []
        for raw in self.graph_nodes:
            node_parameters = _substitute(raw.get("parameters", {}), values)
            nodes.append(TransitionNode(
                id=str(raw["id"]), kind=str(raw["kind"]),
                inputs=tuple(map(str, raw.get("inputs", ()))),
                parameters=node_parameters,
            ))
        program = TransitionProgram(
            transition_kind=self.id, width=int(width), height=int(height),
            nodes=tuple(nodes), output_node=self.output_node,
            random_seed=int(random_seed) & 0xFFFFFFFF,
            schema_version=PROGRAM_SCHEMA_VERSION,
        )
        program.validate()
        return program

    def load_assets(self) -> dict[str, RgbaAsset]:
        if not self.assets:
            return {}
        source = self.source_path.resolve()
        signature = _package_signature(source)
        with _ASSET_CACHE_LOCK:
            cached = _ASSET_CACHE.get(source)
            if cached is not None and cached[0] == signature:
                return dict(cached[1])

            # Keep the short package decode inside the cache lock so playback
            # and export opening simultaneously cannot decode/hash the same
            # immutable asset set twice.
            result: dict[str, RgbaAsset] = {}
            with zipfile.ZipFile(source) as archive:
                for item in self.assets:
                    data = archive.read(item.path)
                    if item.format != "rgba8":
                        raise TransitionPackageError(
                            f"Format d'asset non pris en charge : {item.format}"
                        )
                    result[item.name] = RgbaAsset(item.width, item.height, data)

            # Publish only after the whole package decoded successfully. Replacing
            # a .cuttransition file changes its signature and invalidates the entry
            # automatically on the next call.
            _ASSET_CACHE[source] = (signature, result)
            # Avoid keeping assets from uninstalled/replaced packages forever.
            if len(_ASSET_CACHE) > 96:
                stale = [path for path in _ASSET_CACHE if not path.exists()]
                for path in stale:
                    _ASSET_CACHE.pop(path, None)
                while len(_ASSET_CACHE) > 96:
                    _ASSET_CACHE.pop(next(iter(_ASSET_CACHE)))
            return dict(result)


def bundled_package_directory() -> Path:
    override = os.environ.get("CUVIO_TRANSITION_PACKAGES")
    if override:
        return Path(override)
    return Path(__file__).resolve().parents[3] / "resources" / "transition_packages"


def user_package_directory() -> Path:
    base = os.environ.get("LOCALAPPDATA")
    if base:
        return Path(base) / "Cuvio" / "TransitionPackages"
    return Path.home() / ".cuvio" / "transition_packages"


class TransitionPackageRegistry:
    def __init__(self, directories: Iterable[Path] | None = None) -> None:
        self.directories = tuple(directories or (bundled_package_directory(), user_package_directory()))
        self._packages: dict[str, TransitionPackage] = {}
        self._errors: list[str] = []
        self.reload()

    @property
    def errors(self) -> tuple[str, ...]:
        return tuple(self._errors)

    def reload(self) -> None:
        found: dict[str, TransitionPackage] = {}
        errors: list[str] = []
        for directory in self.directories:
            if not directory.is_dir():
                continue
            for path in sorted(directory.glob("*.cuttransition")):
                try:
                    package = load_transition_package(path)
                except (OSError, zipfile.BadZipFile, json.JSONDecodeError, TransitionPackageError) as exc:
                    errors.append(f"{path.name}: {exc}")
                    continue
                found[package.id] = package
        self._packages = found
        self._errors = errors

    def get(self, identifier: str) -> TransitionPackage | None:
        return self._packages.get(str(identifier))

    def ids(self) -> tuple[str, ...]:
        return tuple(self._packages)

    def packages(self) -> tuple[TransitionPackage, ...]:
        return tuple(self._packages.values())

    def install(self, archive_path: Path) -> TransitionPackage:
        package = load_transition_package(Path(archive_path))
        destination_dir = self.directories[-1]
        destination_dir.mkdir(parents=True, exist_ok=True)
        destination = destination_dir / f"{package.id}.cuttransition"
        with tempfile.NamedTemporaryFile(prefix=f".{package.id}-", suffix=".tmp", dir=destination_dir, delete=False) as handle:
            temporary = Path(handle.name)
        try:
            shutil.copyfile(archive_path, temporary)
            load_transition_package(temporary)
            os.replace(temporary, destination)
        finally:
            temporary.unlink(missing_ok=True)
        self.reload()
        installed = self.get(package.id)
        if installed is None:
            raise TransitionPackageError("Le paquet installé n'a pas pu être rechargé.")
        return installed

    def uninstall(self, identifier: str) -> bool:
        package = self.get(identifier)
        user_dir = self.directories[-1].resolve()
        if package is None or package.source_path.parent.resolve() != user_dir:
            return False
        package.source_path.unlink(missing_ok=True)
        self.reload()
        return True


def load_transition_package(path: Path) -> TransitionPackage:
    path = Path(path)
    if path.stat().st_size > MAX_PACKAGE_BYTES:
        raise TransitionPackageError("paquet trop volumineux")
    with zipfile.ZipFile(path) as archive:
        infos = archive.infolist()
        if len(infos) > MAX_ARCHIVE_MEMBERS:
            raise TransitionPackageError("trop de fichiers dans le paquet")
        total = 0
        names: set[str] = set()
        for info in infos:
            _validate_member(info)
            total += int(info.file_size)
            if total > MAX_UNCOMPRESSED_BYTES:
                raise TransitionPackageError("contenu décompressé trop volumineux")
            names.add(info.filename)
        if "manifest.json" not in names:
            raise TransitionPackageError("manifest.json manquant")
        manifest_info = archive.getinfo("manifest.json")
        if manifest_info.file_size > MAX_MANIFEST_BYTES:
            raise TransitionPackageError("manifeste trop volumineux")
        raw = json.loads(archive.read(manifest_info).decode("utf-8"))
        package = _parse_manifest(raw, path, names)
        if _version_tuple(CUVIO_VERSION) < _version_tuple(package.min_cutdeck_version):
            raise TransitionPackageError(
                f"Cuvio {package.min_cutdeck_version} ou plus récent est requis"
            )
        for asset in package.assets:
            expected = asset.width * asset.height * 4
            actual = archive.getinfo(asset.path).file_size
            if actual != expected:
                raise TransitionPackageError(f"{asset.name}: taille RGBA invalide")
        # Compile a tiny program now so malformed topology never reaches render.
        package.compile(16, 9)
        return package


def _validate_member(info: zipfile.ZipInfo) -> None:
    name = info.filename
    pure = PurePosixPath(name)
    if not name or name.startswith(("/", "\\")) or ".." in pure.parts or "\\" in name:
        raise TransitionPackageError("chemin dangereux dans le paquet")
    unix_mode = (info.external_attr >> 16) & 0xFFFF
    if unix_mode and stat.S_ISLNK(unix_mode):
        raise TransitionPackageError("les liens symboliques sont interdits")


def _parse_manifest(data: Any, source: Path, archive_names: set[str]) -> TransitionPackage:
    if not isinstance(data, dict):
        raise TransitionPackageError("la racine du manifeste doit être un objet")
    if int(data.get("schema_version", 0)) != PACKAGE_SCHEMA_VERSION:
        raise TransitionPackageError("version de format .cuttransition incompatible")
    identifier = str(data.get("id", ""))
    if not IDENTIFIER.fullmatch(identifier):
        raise TransitionPackageError("identifiant de paquet invalide")
    version = str(data.get("version", ""))
    minimum = str(data.get("min_cutdeck_version", "0.4.5.16"))
    if not VERSION.fullmatch(version) or not VERSION.fullmatch(minimum):
        raise TransitionPackageError("numéro de version invalide")
    raw_parameters = data.get("parameters", [])
    if not isinstance(raw_parameters, list) or len(raw_parameters) > MAX_PARAMETERS:
        raise TransitionPackageError("liste de paramètres invalide")
    parameters: list[PackageParameter] = []
    parameter_names: set[str] = set()
    for raw in raw_parameters:
        parameter = _parse_parameter(raw)
        if parameter.name in parameter_names:
            raise TransitionPackageError("paramètre dupliqué")
        parameter_names.add(parameter.name)
        parameters.append(parameter)
    graph = data.get("graph")
    if not isinstance(graph, dict) or not isinstance(graph.get("nodes"), list):
        raise TransitionPackageError("graphe de transition manquant")
    graph_nodes: list[dict[str, Any]] = []
    declared_asset_references: set[str] = set()
    for raw_node in graph["nodes"]:
        if not isinstance(raw_node, dict):
            raise TransitionPackageError("nœud de graphe invalide")
        kind = str(raw_node.get("kind", ""))
        if kind not in ALLOWED_NODE_KINDS:
            raise TransitionPackageError(f"nœud interdit : {kind}")
        parameters_value = raw_node.get("parameters", {})
        _validate_parameter_references(parameters_value, parameter_names)
        if kind == "sprite":
            declared_asset_references.add(str(parameters_value.get("asset", "")))
        graph_nodes.append({
            "id": str(raw_node.get("id", "")), "kind": kind,
            "inputs": list(raw_node.get("inputs", [])),
            "parameters": parameters_value,
        })
    raw_assets = data.get("assets", [])
    if not isinstance(raw_assets, list):
        raise TransitionPackageError("liste d'assets invalide")
    assets: list[PackageAsset] = []
    asset_names: set[str] = set()
    for raw_asset in raw_assets:
        if not isinstance(raw_asset, dict):
            raise TransitionPackageError("asset invalide")
        name = str(raw_asset.get("name", ""))
        asset_path = str(raw_asset.get("path", ""))
        asset_format = str(raw_asset.get("format", "rgba8"))
        width, height = int(raw_asset.get("width", 0)), int(raw_asset.get("height", 0))
        if not IDENTIFIER.fullmatch(name) or name in asset_names:
            raise TransitionPackageError("identifiant d'asset invalide")
        if asset_path not in archive_names or not asset_path.startswith("assets/"):
            raise TransitionPackageError(f"asset absent : {asset_path}")
        if asset_format not in ASSET_FORMATS or width <= 0 or height <= 0 or width * height > 16_777_216:
            raise TransitionPackageError("format ou dimensions d'asset invalides")
        asset_names.add(name)
        assets.append(PackageAsset(name, asset_path, asset_format, width, height))
    missing_assets = declared_asset_references - asset_names
    if missing_assets:
        raise TransitionPackageError(
            f"asset de sprite non déclaré : {sorted(missing_assets)[0]}"
        )
    output_node = str(graph.get("output_node", "out"))
    matching_outputs = [
        item for item in graph_nodes if item["id"] == output_node and item["kind"] == "output"
    ]
    if len(matching_outputs) != 1 or len(matching_outputs[0]["inputs"]) != 1:
        raise TransitionPackageError("la sortie doit désigner un nœud output à une entrée")
    alignments = tuple(str(item) for item in data.get("alignments", ["center"]))
    if not alignments or any(item not in {"before", "center", "after"} for item in alignments):
        raise TransitionPackageError("alignements invalides")
    default_alignment = str(data.get("default_alignment", alignments[0]))
    if default_alignment not in alignments:
        raise TransitionPackageError("alignement par défaut invalide")
    return TransitionPackage(
        id=identifier,
        label=str(data.get("label", identifier)).strip() or identifier,
        description=str(data.get("description", "")).strip(),
        family=str(data.get("family", "Créatif V2")).strip() or "Créatif V2",
        author=str(data.get("author", "")).strip(), version=version,
        min_cutdeck_version=minimum,
        default_duration_us=max(80_000, min(10_000_000, int(data.get("default_duration_us", 800_000)))),
        duration_editable=bool(data.get("duration_editable", True)),
        alignments=alignments, default_alignment=default_alignment,
        parameters=tuple(parameters), assets=tuple(assets),
        graph_nodes=tuple(graph_nodes), output_node=output_node,
        source_path=source,
    )


def _parse_parameter(raw: Any) -> PackageParameter:
    if not isinstance(raw, dict):
        raise TransitionPackageError("paramètre invalide")
    name = str(raw.get("name", ""))
    kind = str(raw.get("type", "number"))
    if not IDENTIFIER.fullmatch(name) or kind not in PARAMETER_TYPES:
        raise TransitionPackageError("définition de paramètre invalide")
    raw_choices = raw.get("choices", [])
    choices: tuple[tuple[str, str], ...] = ()
    if kind == "choice":
        if not isinstance(raw_choices, list) or not raw_choices:
            raise TransitionPackageError(f"{name}: choix manquants")
        choices = tuple(
            (str(item.get("value", "")), str(item.get("label", item.get("value", ""))))
            if isinstance(item, dict) else (str(item), str(item))
            for item in raw_choices
        )
    minimum = _optional_float(raw.get("minimum"))
    maximum = _optional_float(raw.get("maximum"))
    if minimum is not None and maximum is not None and minimum > maximum:
        raise TransitionPackageError(f"{name}: bornes inversées")
    initial = PackageParameter(
        name=name, label=str(raw.get("label", name)), type=kind,
        default=raw.get("default", False if kind == "boolean" else 0),
        minimum=minimum, maximum=maximum, step=_optional_float(raw.get("step")),
        unit=str(raw.get("unit", "")), choices=choices,
    )
    return PackageParameter(
        name=initial.name, label=initial.label, type=initial.type,
        default=initial.normalize(initial.default), minimum=initial.minimum,
        maximum=initial.maximum, step=initial.step, unit=initial.unit,
        choices=initial.choices,
    )


def _optional_float(value: Any) -> float | None:
    if value is None:
        return None
    try:
        return float(value)
    except (TypeError, ValueError) as exc:
        raise TransitionPackageError("borne numérique invalide") from exc


def _version_tuple(value: str) -> tuple[int, ...]:
    numeric = str(value).split("-", 1)[0].split("+", 1)[0]
    parts = tuple(int(item) for item in numeric.split("."))
    return parts + (0,) * (4 - len(parts))


def _validate_parameter_references(value: Any, names: set[str]) -> None:
    if isinstance(value, dict):
        if set(value) == {"$parameter"}:
            if str(value["$parameter"]) not in names:
                raise TransitionPackageError("référence vers un paramètre inconnu")
            return
        for item in value.values():
            _validate_parameter_references(item, names)
    elif isinstance(value, list):
        for item in value:
            _validate_parameter_references(item, names)
    elif not isinstance(value, (str, int, float, bool)) and value is not None:
        raise TransitionPackageError("valeur de graphe non sérialisable")


def _substitute(value: Any, parameters: Mapping[str, Any]) -> Any:
    if isinstance(value, dict):
        if set(value) == {"$parameter"}:
            return parameters[str(value["$parameter"])]
        return {str(key): _substitute(item, parameters) for key, item in value.items()}
    if isinstance(value, list):
        return [_substitute(item, parameters) for item in value]
    return value


TRANSITION_PACKAGES = TransitionPackageRegistry()


def transition_package(identifier: str) -> TransitionPackage | None:
    return TRANSITION_PACKAGES.get(identifier)


def package_transition_ids() -> tuple[str, ...]:
    return TRANSITION_PACKAGES.ids()


def package_property_schema(identifier: str) -> tuple[PackageParameter, ...]:
    package = transition_package(identifier)
    return package.parameters if package is not None else ()


def compile_package_transition(
    identifier: str, width: int, height: int, *, parameters: Mapping[str, Any] | None = None,
    random_seed: int = 0,
) -> tuple[TransitionProgram, dict[str, RgbaAsset]]:
    package = transition_package(identifier)
    if package is None:
        raise TransitionPackageError(f"Transition introuvable : {identifier}")
    return (
        package.compile(width, height, parameters=parameters, random_seed=random_seed),
        package.load_assets(),
    )
