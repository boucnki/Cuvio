"""V0.17.0 : bibliothèque de sons (sans Qt).

Deux sources :

* **le pack Cuvio** : des sons synthétisés par Cuvio, livrés dans
  ``resources/sounds/pack`` avec leur ``catalogue.json`` (titres, catégories,
  étiquettes, durées, formes d'onde). Licence CC0.
* **Ma bibliothèque** : un dossier de l'utilisateur (par défaut
  ``Documents/Cuvio/Ma bibliothèque``). Chacun y met ses sons et ses petits
  clips ; les sous-dossiers servent d'étiquettes. Les durées et formes d'onde
  sont gardées dans un index (``bibliotheque-index.json``) : un fichier n'est
  relu que s'il a changé.

Un son du pack posé dans un projet est d'abord copié dans un dossier stable
(``%LOCALAPPDATA%/Cuvio/Sons/pack-v1``) : le projet ne dépend pas du dossier
d'installation de Cuvio, qui change à chaque version.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import threading
import unicodedata
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field
from pathlib import Path

AUDIO_EXTENSIONS = frozenset({".mp3", ".wav", ".m4a", ".aac", ".flac", ".ogg", ".opus",
                              ".wma", ".aif", ".aiff"})
VIDEO_EXTENSIONS = frozenset({".mp4", ".mov", ".mkv", ".avi", ".m4v", ".webm"})
IMAGE_EXTENSIONS = frozenset({".png", ".jpg", ".jpeg", ".webp"})
LIBRARY_EXTENSIONS = AUDIO_EXTENSIONS | VIDEO_EXTENSIONS | IMAGE_EXTENSIONS

SOUND_MIME_TYPE = "application/x-cuvio-sound-ids"   # glisser-déposer : ids, un par ligne
PEAK_COUNT = 48
PEAKS_MAX_DURATION_US = 120_000_000   # formes d'onde : fichiers de moins de 2 min
INDEX_VERSION = 1
MAX_USER_FILES = 5_000

CATEGORY_ALL = "tout"
CATEGORY_FAVORITES = "favoris"
CATEGORY_USER = "perso"

# Mots courants qui ne sont pas dans les étiquettes : la recherche les traduit.
SYNONYMS: dict[str, tuple[str, ...]] = {
    "rire": ("comique", "humour", "blague"),
    "lol": ("comique", "humour", "blague"),
    "drole": ("comique", "humour", "cartoon"),
    "funny": ("comique", "humour", "cartoon"),
    "boum": ("boom", "explosion", "impact"),
    "bam": ("impact", "coup", "choc"),
    "transition": ("whoosh", "swoosh"),
    "swipe": ("swoosh", "whoosh"),
    "fail": ("echec", "rate"),
    "win": ("victoire", "succes"),
    "suspens": ("suspense",),
    "peur": ("horreur", "suspense"),
    "scary": ("horreur", "peur"),
    "money": ("argent", "caisse"),
    "jeu": ("8-bit", "jeu video"),
    "game": ("8-bit", "jeu video"),
    "retro": ("8-bit",),
    "bruitage": (),
    "son": (),
    "sound": (),
    "effet": (),
}


def normalized(text: str) -> str:
    """Minuscules, sans accents, ponctuation → espaces."""

    decomposed = unicodedata.normalize("NFKD", str(text).casefold())
    plain = "".join(ch for ch in decomposed if not unicodedata.combining(ch))
    plain = plain.replace("œ", "oe").replace("æ", "ae")
    return " ".join(re.sub(r"[^0-9a-z]+", " ", plain).split())


def title_from_filename(path: Path) -> str:
    words = re.sub(r"[_\-.]+", " ", path.stem).strip()
    words = " ".join(words.split())
    return (words[:1].upper() + words[1:]) if words else path.name


def kind_of(path: Path) -> str | None:
    suffix = path.suffix.casefold()
    if suffix in AUDIO_EXTENSIONS:
        return "audio"
    if suffix in VIDEO_EXTENSIONS:
        return "video"
    if suffix in IMAGE_EXTENSIONS:
        return "image"
    return None


def resource_root() -> Path:
    from cuvio.services.bundled_fonts import resource_root as root

    return root()


def default_pack_folder() -> Path:
    return resource_root() / "sounds" / "pack"


def data_folder() -> Path:
    override = os.environ.get("CUVIO_SOUND_DATA", "").strip()
    if override:
        return Path(override)
    local = os.environ.get("LOCALAPPDATA", "").strip()
    base = Path(local) if local else Path.home() / ".cuvio"
    return base / "Cuvio"


def default_user_folder() -> Path:
    override = os.environ.get("CUVIO_SOUND_FOLDER", "").strip()
    if override:
        return Path(override)
    return Path.home() / "Documents" / "Cuvio" / "Ma bibliothèque"


@dataclass(slots=True)
class SoundEntry:
    id: str
    title: str
    category: str
    path: Path
    duration_us: int = 0
    kind: str = "audio"
    tags: tuple[str, ...] = ()
    peaks: tuple[int, ...] = ()
    source: str = "pack"          # "pack" | "perso"
    folder: str = ""              # sous-dossier dans Ma bibliothèque
    thumb: str = ""               # V0.17.4 : vignette d'une vidéo (jpg)
    _search: str = field(default="", repr=False)
    _title_key: str = field(default="", repr=False)

    def __post_init__(self) -> None:
        self._title_key = normalized(self.title)
        self._search = " ".join([self._title_key, normalized(" ".join(self.tags)),
                                 normalized(self.folder), normalized(self.category)])

    @property
    def is_pack(self) -> bool:
        return self.source == "pack"

    @property
    def duration_label(self) -> str:
        seconds = self.duration_us / 1_000_000
        if self.kind == "image":
            return "image"
        if seconds < 60:
            return f"{seconds:.1f} s".replace(".", ",")
        return f"{int(seconds // 60)} min {int(seconds % 60):02d}"

    def score(self, tokens: list[list[str]]) -> int:
        """0 si un mot manque ; sinon plus c'est haut, mieux c'est.

        ``tokens`` : pour chaque mot cherché, ses variantes (le mot puis ses
        synonymes)."""

        total = 0
        words = self._search.split()
        title_words = self._title_key.split()
        for variants in tokens:
            best = 0
            for rank, token in enumerate(variants):
                bonus = 0
                if any(word.startswith(token) for word in title_words):
                    bonus = 30
                elif len(token) >= 4 and token in self._title_key:
                    bonus = 18
                elif any(word.startswith(token) for word in words):
                    bonus = 12
                elif len(token) >= 5 and token in self._search:
                    bonus = 6
                if bonus and rank:
                    bonus = max(1, bonus // 3)      # trouvé par un synonyme
                best = max(best, bonus)
            if not best:
                return 0
            total += best
        if tokens and self._title_key.startswith(tokens[0][0]):
            total += 10
        return total


def _query_tokens(query: str) -> list[list[str]]:
    tokens: list[list[str]] = []
    for word in normalized(query).split():
        if word in SYNONYMS and not SYNONYMS[word]:
            continue        # « son », « effet »… : n'apportent rien
        tokens.append([word, *SYNONYMS.get(word, ())])
    return tokens


class SoundLibrary:
    """Catalogue des sons : pack + Ma bibliothèque. Sûr entre fils pour la
    lecture ; ``scan_user`` peut tourner dans un fil de fond."""

    def __init__(
        self,
        *,
        pack_folder: Path | None = None,
        user_folder: Path | None = None,
        data_dir: Path | None = None,
        ffmpeg: str | None = None,
        ffprobe: str | None = None,
    ) -> None:
        self.pack_folder = Path(pack_folder) if pack_folder else default_pack_folder()
        self.user_folder = Path(user_folder) if user_folder else default_user_folder()
        self.data_dir = Path(data_dir) if data_dir else data_folder()
        self._ffmpeg = ffmpeg
        self._ffprobe = ffprobe
        self._lock = threading.RLock()
        self._pack: list[SoundEntry] | None = None
        self._pack_version = 1
        self._categories: dict[str, str] = {}
        self._user: list[SoundEntry] = []
        self._favorites: set[str] | None = None

    # -- outils ---------------------------------------------------------------

    def _tools(self) -> tuple[str | None, str | None]:
        if self._ffmpeg is None or self._ffprobe is None:
            try:
                from cuvio.infrastructure.ffmpeg_tools import FFmpegTools

                tools = FFmpegTools.locate()
                self._ffmpeg = self._ffmpeg or tools.ffmpeg or ""
                self._ffprobe = self._ffprobe or tools.ffprobe or ""
            except Exception:  # noqa: BLE001 - pas d'outil : pas de durée
                self._ffmpeg = self._ffmpeg or ""
                self._ffprobe = self._ffprobe or ""
        return self._ffmpeg or None, self._ffprobe or None

    # -- pack -----------------------------------------------------------------

    def _load_pack(self) -> list[SoundEntry]:
        with self._lock:
            if self._pack is not None:
                return self._pack
            entries: list[SoundEntry] = []
            try:
                data = json.loads((self.pack_folder / "catalogue.json").read_text(encoding="utf-8"))
            except (OSError, ValueError):
                data = {}
            self._pack_version = int(data.get("version", 1) or 1)
            self._categories = {str(k): str(v) for k, v in dict(data.get("categories", {})).items()}
            for item in data.get("sounds", []):
                try:
                    path = self.pack_folder / str(item["file"])
                    entries.append(SoundEntry(
                        id=f"pack:{item['key']}",
                        title=str(item["title"]),
                        category=str(item.get("category", "")),
                        path=path,
                        duration_us=int(item.get("duration_us", 0)),
                        tags=tuple(str(tag) for tag in item.get("tags", [])),
                        peaks=tuple(int(v) for v in item.get("peaks", [])),
                        source="pack",
                    ))
                except (KeyError, TypeError, ValueError):
                    continue
            self._pack = entries
            return entries

    @property
    def pack_version(self) -> int:
        self._load_pack()
        return self._pack_version

    def categories(self) -> dict[str, str]:
        """Catégories du pack, dans l'ordre du catalogue."""

        self._load_pack()
        return dict(self._categories)

    def pack_entries(self) -> list[SoundEntry]:
        return list(self._load_pack())

    def user_entries(self) -> list[SoundEntry]:
        with self._lock:
            return list(self._user)

    def user_folders(self) -> list[str]:
        """Dossiers de premier niveau de Ma bibliothèque (servent de catégories)."""

        # V0.17.4 : un dossier qui ne contient que des sous-dossiers (un zip
        # décompressé dans son propre dossier, par exemple) laisse la place
        # à ses sous-dossiers.
        folders = [e.folder for e in self.user_entries() if e.folder]
        tops = {folder.split("/", 1)[0] for folder in folders}
        result: set[str] = set()
        for top in tops:
            direct = any(folder == top for folder in folders)
            subs = {"/".join(folder.split("/")[:2]) for folder in folders
                    if folder.startswith(top + "/")}
            if direct or not subs:
                result.add(top)
            else:
                result.update(subs)
        return sorted(result, key=normalized)

    def entries(self) -> list[SoundEntry]:
        return self.pack_entries() + self.user_entries()

    def entry(self, entry_id: str) -> SoundEntry | None:
        return next((e for e in self.entries() if e.id == entry_id), None)

    # -- recherche --------------------------------------------------------------

    def search(self, query: str = "", category: str = CATEGORY_ALL) -> list[SoundEntry]:
        pool = self.entries()
        if category == CATEGORY_FAVORITES:
            favorites = self.favorites()
            pool = [e for e in pool if e.id in favorites]
        elif category == CATEGORY_USER:
            pool = [e for e in pool if not e.is_pack]
        elif category.startswith(CATEGORY_USER + ":"):
            # V0.17.1 : un dossier de Ma bibliothèque (et ses sous-dossiers).
            wanted = category.split(":", 1)[1]
            pool = [e for e in pool if not e.is_pack
                    and (e.folder == wanted or e.folder.startswith(wanted + "/"))]
        elif category and category != CATEGORY_ALL:
            pool = [e for e in pool if e.category == category]
        tokens = _query_tokens(query)
        if not tokens:
            return pool
        scored = [(entry.score(tokens), index, entry) for index, entry in enumerate(pool)]
        found = [item for item in scored if item[0] > 0]
        if not found and len(tokens) > 1:
            # Aucun son n'a tous les mots : ceux qui en ont le plus.
            found = []
            for index, entry in enumerate(pool):
                partial = sum(entry.score([variants]) for variants in tokens)
                if partial:
                    found.append((partial, index, entry))
        found.sort(key=lambda item: (-item[0], item[1]))
        return [entry for _score, _index, entry in found]

    # -- favoris ----------------------------------------------------------------

    def _settings_path(self) -> Path:
        return self.data_dir / "bibliotheque-sons.json"

    def _read_settings(self) -> dict:
        try:
            data = json.loads(self._settings_path().read_text(encoding="utf-8"))
            return data if isinstance(data, dict) else {}
        except (OSError, ValueError):
            return {}

    def _write_settings(self, data: dict) -> None:
        path = self._settings_path()
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            temporary = path.with_suffix(".tmp")
            temporary.write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")
            os.replace(temporary, path)
        except OSError:
            pass

    def favorites(self) -> set[str]:
        with self._lock:
            if self._favorites is None:
                self._favorites = {str(v) for v in self._read_settings().get("favoris", [])}
            return set(self._favorites)

    def is_favorite(self, entry_id: str) -> bool:
        return entry_id in self.favorites()

    def set_favorite(self, entry_id: str, value: bool) -> None:
        with self._lock:
            favorites = self.favorites()
            if value:
                favorites.add(entry_id)
            else:
                favorites.discard(entry_id)
            self._favorites = favorites
            data = self._read_settings()
            data["favoris"] = sorted(favorites)
            self._write_settings(data)

    # -- chemin stable ----------------------------------------------------------

    def stable_path(self, entry: SoundEntry) -> Path:
        """Fichier à importer dans le projet. Pack : copie dans les données de
        Cuvio (indépendante du dossier d'installation)."""

        if not entry.is_pack:
            return entry.path
        folder = self.data_dir / "Sons" / f"pack-v{self.pack_version}"
        target = folder / entry.path.name
        try:
            size = entry.path.stat().st_size
        except OSError as exc:
            raise FileNotFoundError(f"Son du pack introuvable : {entry.path.name}") from exc
        if target.is_file() and target.stat().st_size == size:
            return target
        folder.mkdir(parents=True, exist_ok=True)
        temporary = target.with_name(target.name + ".tmp")
        shutil.copyfile(entry.path, temporary)
        os.replace(temporary, target)
        return target

    # -- Ma bibliothèque ---------------------------------------------------------

    def ensure_user_folder(self) -> Path:
        self.user_folder.mkdir(parents=True, exist_ok=True)
        return self.user_folder

    def set_user_folder(self, folder: Path) -> None:
        with self._lock:
            self.user_folder = Path(folder)
            self._user = []

    def _index_path(self) -> Path:
        return self.data_dir / "bibliotheque-index.json"

    def _read_index(self) -> dict[str, dict]:
        try:
            data = json.loads(self._index_path().read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return {}
        if not isinstance(data, dict) or data.get("version") != INDEX_VERSION:
            return {}
        files = data.get("files", {})
        return files if isinstance(files, dict) else {}

    def _write_index(self, files: dict[str, dict]) -> None:
        path = self._index_path()
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            temporary = path.with_suffix(".tmp")
            temporary.write_text(json.dumps({"version": INDEX_VERSION, "files": files},
                                            ensure_ascii=False), encoding="utf-8")
            os.replace(temporary, path)
        except OSError:
            pass

    def list_user_files(self) -> list[Path]:
        root = self.user_folder
        if not root.is_dir():
            return []
        found: list[Path] = []
        for current, dirs, files in os.walk(root):
            dirs[:] = sorted(d for d in dirs if not d.startswith("."))
            for name in sorted(files):
                path = Path(current) / name
                if name.startswith(".") or kind_of(path) is None:
                    continue
                found.append(path)
                if len(found) >= MAX_USER_FILES:
                    return found
        return found

    def scan_user(
        self,
        progress: Callable[[int, int], None] | None = None,
        should_stop: Callable[[], bool] | None = None,
    ) -> list[SoundEntry]:
        """Relit Ma bibliothèque. Seuls les fichiers nouveaux ou modifiés sont
        analysés (durée, forme d'onde)."""

        root = self.user_folder
        files = self.list_user_files()
        index = self._read_index()
        fresh: dict[str, dict] = {}
        entries: list[SoundEntry] = []
        changed = False
        for number, path in enumerate(files, start=1):
            if should_stop is not None and should_stop():
                break
            key = str(path)
            try:
                stat = path.stat()
            except OSError:
                continue
            record = index.get(key)
            if (not isinstance(record, dict) or record.get("size") != stat.st_size
                    or record.get("mtime_ns") != stat.st_mtime_ns
                    or (record.get("kind") == "video"
                        and not Path(str(record.get("thumb") or "")).is_file())):
                record = self._analyse(path)
                record.update(size=stat.st_size, mtime_ns=stat.st_mtime_ns)
                changed = True
            fresh[key] = record
            entries.append(self._user_entry(path, root, record))
            if progress is not None:
                progress(number, len(files))
        if changed or set(fresh) != set(index):
            self._write_index(fresh)
        with self._lock:
            if self.user_folder == root:
                self._user = entries
        return list(entries)

    def _user_entry(self, path: Path, root: Path, record: dict) -> SoundEntry:
        try:
            relative = path.parent.relative_to(root)
            folder = "" if str(relative) == "." else relative.as_posix()
        except ValueError:
            folder = ""
        words = re.sub(r"[_\-.]+", " ", path.stem)
        return SoundEntry(
            id=f"file:{path}",
            title=title_from_filename(path),
            category=CATEGORY_USER,
            path=path,
            duration_us=int(record.get("duration_us", 0) or 0),
            kind=str(record.get("kind") or kind_of(path) or "audio"),
            tags=tuple(word for word in (words, folder.replace("/", " ")) if word),
            peaks=tuple(int(v) for v in record.get("peaks", []) or []),
            source="perso",
            folder=folder,
            thumb=str(record.get("thumb") or ""),
        )

    def _analyse(self, path: Path) -> dict:
        kind = kind_of(path) or "audio"
        record: dict = {"kind": kind, "duration_us": 0, "peaks": []}
        if kind == "image":
            return record
        ffmpeg, ffprobe = self._tools()
        flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
        if ffprobe:
            try:
                done = subprocess.run(
                    [ffprobe, "-v", "error", "-show_entries", "format=duration:stream=codec_type",
                     "-of", "json", str(path)],
                    capture_output=True, text=True, timeout=20, creationflags=flags)
                data = json.loads(done.stdout or "{}")
                duration = float(data.get("format", {}).get("duration", 0) or 0)
                record["duration_us"] = int(round(duration * 1_000_000))
                types = {s.get("codec_type") for s in data.get("streams", [])}
                if kind == "video" and "video" not in types and "audio" in types:
                    record["kind"] = "audio"
            except (OSError, subprocess.SubprocessError, ValueError, TypeError):
                pass
        if (ffmpeg and record["kind"] == "audio"
                and 0 < record["duration_us"] <= PEAKS_MAX_DURATION_US):
            record["peaks"] = file_peaks(ffmpeg, path)
        if ffmpeg and record["kind"] == "video":
            thumb = self._thumbnail(ffmpeg, path, record["duration_us"])
            if thumb:
                record["thumb"] = thumb
        return record

    def _thumbnail(self, ffmpeg: str, path: Path, duration_us: int) -> str:
        """V0.17.4 : vignette (image du milieu) d'une vidéo de Ma bibliothèque."""

        import hashlib

        try:
            stat = path.stat()
            key = hashlib.sha1(f"{path}|{stat.st_size}|{stat.st_mtime_ns}".encode("utf-8")).hexdigest()
        except OSError:
            return ""
        folder = self.data_dir / "Vignettes"
        target = folder / f"{key[:20]}.jpg"
        if target.is_file():
            return str(target)
        try:
            folder.mkdir(parents=True, exist_ok=True)
            middle = max(0.0, duration_us / 2_000_000)
            subprocess.run(
                [ffmpeg, "-v", "error", "-nostdin", "-y", "-ss", f"{middle:.3f}", "-i", str(path),
                 "-frames:v", "1", "-vf", "scale=160:-2", "-q:v", "4", str(target)],
                capture_output=True, timeout=20, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        except (OSError, subprocess.SubprocessError):
            return ""
        return str(target) if target.is_file() else ""

    def add_files(self, paths: Iterable[str | Path], subfolder: str = "") -> list[Path]:
        """Copie des fichiers dans Ma bibliothèque (noms jamais écrasés)."""

        target_dir = self.ensure_user_folder()
        if subfolder:
            target_dir = target_dir / subfolder
            target_dir.mkdir(parents=True, exist_ok=True)
        added: list[Path] = []
        for raw in paths:
            source = Path(raw)
            if not source.is_file() or kind_of(source) is None:
                continue
            try:
                if source.resolve().is_relative_to(self.user_folder.resolve()):
                    continue        # déjà dedans
            except OSError:
                pass
            target = unique_path(target_dir / source.name)
            shutil.copy2(source, target)
            added.append(target)
        return added


def unique_path(path: Path) -> Path:
    if not path.exists():
        return path
    for number in range(2, 10_000):
        candidate = path.with_name(f"{path.stem} ({number}){path.suffix}")
        if not candidate.exists():
            return candidate
    raise OSError(f"Trop de fichiers nommés {path.name}")


def file_peaks(ffmpeg: str, path: Path, count: int = PEAK_COUNT) -> list[int]:
    """Forme d'onde réduite (0..100) : son décodé en mono à 2 kHz."""

    flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    try:
        done = subprocess.run(
            [ffmpeg, "-v", "error", "-nostdin", "-i", str(path), "-vn", "-ac", "1",
             "-ar", "2000", "-f", "s16le", "-"],
            capture_output=True, timeout=30, creationflags=flags)
    except (OSError, subprocess.SubprocessError):
        return []
    import numpy as np

    samples = np.frombuffer(done.stdout[: len(done.stdout) // 2 * 2], dtype="<i2")
    if not len(samples):
        return []
    level = np.abs(samples.astype(np.float32))
    chunks = np.array_split(level, count)
    values = np.array([float(c.max()) if len(c) else 0.0 for c in chunks])
    top = float(values.max()) or 1.0
    return [int(round(100 * v / top)) for v in values]


_SHARED: SoundLibrary | None = None
_SHARED_LOCK = threading.Lock()


def shared_library() -> SoundLibrary:
    global _SHARED
    with _SHARED_LOCK:
        if _SHARED is None:
            _SHARED = SoundLibrary()
        return _SHARED


__all__ = [
    "AUDIO_EXTENSIONS", "CATEGORY_ALL", "CATEGORY_FAVORITES", "CATEGORY_USER",
    "LIBRARY_EXTENSIONS", "SOUND_MIME_TYPE", "SoundEntry", "SoundLibrary", "default_user_folder",
    "file_peaks", "kind_of", "normalized", "shared_library", "unique_path",
]
