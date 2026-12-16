"""V0.17.2 : ajoute au pack les sons de mèmes courants (dossier de .ogg rangés
par catégorie, un sous-dossier par catégorie).

    python developpement/dev/ajouter_memes_pack.py <dossier>

Les .ogg sont copiés dans resources/sounds/pack (clé « meme-<nom> ») et ajoutés
à catalogue.json ; relancer le script remplace les entrées « mèmes » existantes.
"""

from __future__ import annotations

import json
import re
import shutil
import subprocess
import sys
import unicodedata
from pathlib import Path

import numpy as np

SR = 48_000
OUT = Path(__file__).resolve().parents[2] / "resources" / "sounds" / "pack"
SOURCE = "Mèmes courants du web"
FOLDERS = {   # V0.17.3 : rangés dans les catégories communes, sans « Mèmes › »
    "Voix": ("voix", "voix"),
    "Mèmes": ("memes", "mème"),
    "Réactions": ("reactions", "réaction"),
    "Bruitages": ("bruitages", "bruitage"),
    "Jeux et applis": ("jeux", "jeu appli"),
    "Transitions": ("transitions", "transition"),
    "Suspense et musiques": ("suspense", "suspense musique"),
}


def slug(text: str) -> str:
    text = unicodedata.normalize("NFKD", text).encode("ascii", "ignore").decode()
    return re.sub(r"[^a-z0-9]+", "-", text.lower()).strip("-")


def decode(path: Path) -> np.ndarray:
    raw = subprocess.run(["ffmpeg", "-v", "error", "-i", str(path), "-f", "f32le", "-ac", "2",
                          "-ar", str(SR), "-"], capture_output=True, check=True).stdout
    return np.frombuffer(raw, np.float32).reshape(-1, 2).T


def peaks(x: np.ndarray, count: int = 48) -> list[int]:
    level = np.max(np.abs(x), axis=0)
    values = np.array([float(np.max(c)) if len(c) else 0.0 for c in np.array_split(level, count)])
    top = float(np.max(values)) or 1.0
    return [int(round(100 * v / top)) for v in values]


def main(argv: list[str]) -> int:
    root = Path(argv[0])
    catalogue_path = OUT / "catalogue.json"
    catalogue = json.loads(catalogue_path.read_text(encoding="utf-8"))
    for old in [s for s in catalogue["sounds"] if s["source"] == SOURCE]:
        (OUT / old["file"]).unlink(missing_ok=True)
    catalogue["sounds"] = [s for s in catalogue["sounds"] if s["source"] != SOURCE]
    keys = {s["key"] for s in catalogue["sounds"]}
    count = 0
    for folder, (category, label) in FOLDERS.items():
        for path in sorted((root / folder).glob("*.ogg")):
            key = f"meme-{slug(path.stem)}"
            while key in keys:
                key += "-2"
            keys.add(key)
            shutil.copyfile(path, OUT / f"{key}.ogg")
            data = decode(path)
            catalogue["sounds"].append({
                "key": key, "title": path.stem, "category": category,
                "tags": ["meme", "memes", label],
                "source": SOURCE, "duration_us": int(round(data.shape[1] / SR * 1e6)),
                "file": f"{key}.ogg", "peaks": peaks(data),
            })
            count += 1
    catalogue["version"] = max(int(catalogue.get("version", 0)), 4)
    catalogue_path.write_text(json.dumps(catalogue, ensure_ascii=False, indent=1), encoding="utf-8")
    print(f"{count} mèmes ajoutés, {len(catalogue['sounds'])} sons au total")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
