"""Validated local library for user-imported IRIDAS ``.cube`` 3D LUTs."""
from __future__ import annotations

from dataclasses import dataclass
import hashlib
import os
from pathlib import Path
import re
from uuid import uuid4

from cuvio.core.exceptions import LutError


@dataclass(frozen=True, slots=True)
class LutInfo:
    name: str
    path: Path
    cube_size: int


class LutLibraryService:
    MAX_FILE_BYTES = 32 * 1024 * 1024
    MAX_CUBE_SIZE = 65

    def __init__(self, root: str | Path | None = None) -> None:
        self.root = Path(root) if root is not None else self._default_root()

    def import_lut(self, source: str | Path) -> LutInfo:
        source_path = Path(source).expanduser().resolve()
        info = self.inspect(source_path)
        payload = source_path.read_bytes()
        digest = hashlib.sha256(payload).hexdigest()[:24]
        safe_name = self._safe_name(info.name or source_path.stem)
        destination = self.root / f"{safe_name}--{digest}.cube"
        self.root.mkdir(parents=True, exist_ok=True)
        if not destination.is_file() or destination.read_bytes() != payload:
            temporary = destination.with_name(
                f".{destination.name}.{uuid4().hex}.tmp"
            )
            try:
                temporary.write_bytes(payload)
                temporary.replace(destination)
            finally:
                temporary.unlink(missing_ok=True)
        return LutInfo(info.name, destination.resolve(), info.cube_size)

    def list_luts(self) -> list[LutInfo]:
        result: list[LutInfo] = []
        if not self.root.is_dir():
            return result
        for path in self.root.glob("*.cube"):
            try:
                result.append(self.inspect(path))
            except LutError:
                continue
        return sorted(result, key=lambda item: item.name.casefold())

    def inspect(self, source: str | Path) -> LutInfo:
        path = Path(source).expanduser().resolve()
        if path.suffix.casefold() != ".cube":
            raise LutError("Sélectionnez un fichier LUT au format .cube.")
        try:
            size_bytes = path.stat().st_size
        except OSError as exc:
            raise LutError(f"LUT introuvable : {path.name}") from exc
        if size_bytes <= 0 or size_bytes > self.MAX_FILE_BYTES:
            raise LutError("Cette LUT est vide ou anormalement volumineuse.")
        try:
            text = path.read_text(encoding="utf-8-sig", errors="replace")
        except OSError as exc:
            raise LutError(f"Impossible de lire la LUT : {path.name}") from exc

        title = ""
        cube_size = 0
        data_rows = 0
        for raw_line in text.splitlines():
            line = raw_line.split("#", 1)[0].strip()
            if not line:
                continue
            upper = line.upper()
            if upper.startswith("TITLE"):
                match = re.match(r'^TITLE\s+["\']?(.*?)["\']?$', line, re.I)
                if match:
                    title = match.group(1).strip().strip('"\'')
                continue
            if upper.startswith("LUT_1D_SIZE"):
                raise LutError(
                    "Cette LUT .cube est une LUT 1D. Cuvio accepte les LUT 3D."
                )
            if upper.startswith("LUT_3D_SIZE"):
                try:
                    cube_size = int(line.split()[1])
                except (IndexError, ValueError) as exc:
                    raise LutError("La taille LUT_3D_SIZE est invalide.") from exc
                continue
            if upper.startswith(("DOMAIN_MIN", "DOMAIN_MAX")):
                self._validate_triplet(line, "domaine")
                continue
            if line[0].isalpha():
                continue
            self._validate_triplet(line, "valeur")
            data_rows += 1

        if not 2 <= cube_size <= self.MAX_CUBE_SIZE:
            raise LutError(
                f"La LUT doit déclarer LUT_3D_SIZE entre 2 et {self.MAX_CUBE_SIZE}."
            )
        expected = cube_size**3
        if data_rows != expected:
            raise LutError(
                f"LUT incomplète : {data_rows} valeurs trouvées, {expected} attendues."
            )
        display_name = title or self._display_name(path)
        return LutInfo(display_name, path, cube_size)

    @staticmethod
    def _validate_triplet(line: str, kind: str) -> None:
        values = line.split()
        if values and values[0][0].isalpha():
            values = values[1:]
        if len(values) != 3:
            raise LutError(f"Une {kind} de la LUT ne contient pas trois nombres.")
        try:
            numbers = [float(value) for value in values]
        except ValueError as exc:
            raise LutError(f"Une {kind} de la LUT est invalide.") from exc
        if not all(number == number and abs(number) != float("inf") for number in numbers):
            raise LutError(f"Une {kind} de la LUT n’est pas un nombre fini.")

    @staticmethod
    def _safe_name(value: str) -> str:
        cleaned = re.sub(r"[^A-Za-z0-9._-]+", "-", value).strip("-._")
        return (cleaned or "lut")[:80]

    @staticmethod
    def _display_name(path: Path) -> str:
        stem = path.stem
        return stem.rsplit("--", 1)[0] if "--" in stem else stem

    @staticmethod
    def _default_root() -> Path:
        local_data = os.environ.get("LOCALAPPDATA")
        if local_data:
            return Path(local_data) / "Cuvio" / "LUTs"
        return Path.home() / ".local" / "share" / "cuvio" / "luts"
