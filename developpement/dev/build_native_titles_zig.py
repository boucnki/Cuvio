from __future__ import annotations

import argparse
from pathlib import Path
import shutil
import subprocess


ROOT = Path(__file__).resolve().parents[2]
DEV = ROOT / "developpement"


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Cross-compile le moteur de titres Windows x64 avec Zig."
    )
    parser.add_argument("--zig", type=Path, help="Chemin de l'exécutable zig")
    args = parser.parse_args()
    zig = args.zig or (Path(found) if (found := shutil.which("zig")) else None)
    if zig is None or not zig.is_file():
        parser.error("zig est introuvable ; utilisez --zig CHEMIN")

    output = DEV / "build" / "text_renderer"
    output.mkdir(parents=True, exist_ok=True)
    common = [
        str(zig), "c++", "-target", "x86_64-windows-gnu", "-std=c++20",
        "-O2", "-Wno-nullability-completeness",
        f"-I{DEV / 'native' / 'text_renderer' / 'include'}",
    ]
    dll = output / "cutdeck_text_renderer.dll"
    subprocess.run(
        common + [
            "-shared", "-DCUVIO_TEXT_RENDERER_BUILD=1",
            "-DWIN32_LEAN_AND_MEAN=1", "-DNOMINMAX=1", "-DUNICODE=1",
            "-D_UNICODE=1",
            str(DEV / "native" / "text_renderer" / "src" / "cutdeck_text_renderer.cpp"),
            "-o", str(dll), "-ld2d1", "-ld3d11", "-ldwrite", "-ldxgi",
            "-lole32", "-lwindowscodecs",
        ],
        check=True,
    )
    subprocess.run(
        common + [
            str(DEV / "native" / "text_renderer" / "tests" / "cutdeck_text_renderer_validation.cpp"),
            str(output / "cutdeck_text_renderer.lib"),
            "-o", str(output / "cutdeck_text_renderer_validation.exe"),
            "-lpsapi",
        ],
        check=True,
    )
    destination = ROOT / "resources" / "native" / dll.name
    binary_destination = DEV / "native" / "bin" / dll.name
    import_library = output / "cutdeck_text_renderer.lib"
    binary_import_library = DEV / "native" / "bin" / import_library.name
    validation = output / "cutdeck_text_renderer_validation.exe"
    binary_validation = DEV / "native" / "bin" / validation.name
    binary_destination.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(dll, destination)
    shutil.copy2(dll, binary_destination)
    if import_library.is_file():
        shutil.copy2(import_library, binary_import_library)
    if validation.is_file():
        shutil.copy2(validation, binary_validation)
    print(destination)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
