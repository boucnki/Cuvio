"""Claude va chercher des images et des vidéos d'illustration (V0.18.6).

Clément : « Claude peut aller chercher des images ou autre et les incorporer
direct dans le montage ». Un vlog parlé « pas assez dynamique » manque surtout
d'images qui montrent ce que l'on dit (le lieu, l'objet, la personne citée).

``search_visuals`` cherche dans des banques LIBRES DE DROITS et montre à Claude
une planche des vignettes numérotées (il choisit en voyant) :

- Openverse (photos sous licences Creative Commons, sans clé) ;
- Wikimedia Commons (photos, logos, cartes et vidéos libres, sans clé) ;
- Pexels et Pixabay (photos ET vidéos d'illustration, licence libre, avec une
  clé gratuite à coller dans Claude › Clés des banques d'images).

Seules les licences qui permettent de modifier et de publier une vidéo, même
monétisée, sont gardées (pas de « NC » ni de « ND »). ``add_visual`` télécharge
le fichier dans « Visuels web » (à côté du projet), écrit son crédit à côté
(``.credit.json``), l'importe et le pose : plein écran, incrustation ou fond,
avec un mouvement lent pour une photo. ``publish_kit`` reprend les crédits.
"""

from __future__ import annotations

import base64
import json
import os
import re
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from dataclasses import asdict, dataclass, field
from html import unescape
from pathlib import Path

from PySide6.QtCore import QSettings, QTimer

from cuvio.claude_connector.tools import Reply, micro, seconds

USER_AGENT = "Cuvio/1.13.0 (logiciel de montage video gratuit pour Windows)"
TIMEOUT_S = 20
MAX_DOWNLOAD_BYTES = 400 * 1024 * 1024
SETTING_PEXELS = "claude/cle_pexels"
SETTING_PIXABAY = "claude/cle_pixabay"
SETTING_FREESOUND = "claude/cle_freesound"
FOLDER_NAME = "Visuels web"
CREDIT_SUFFIX = ".credit.json"
_BAD_LICENSES = re.compile(r"\b(nc|nd)\b|non[- ]?commercial|no ?deriv|fair use|copyright|all rights",
                           re.IGNORECASE)


@dataclass
class Visual:
    id: str
    source: str                      # openverse, wikimedia, pexels, pixabay, utilisateur
    kind: str                        # photo | video
    title: str
    author: str
    license: str
    license_url: str
    page_url: str
    download_url: str
    thumb_url: str
    width: int = 0
    height: int = 0
    duration: float = 0.0
    credit_required: bool = True
    share_alike: bool = False
    extra: dict = field(default_factory=dict)

    def credit_line(self) -> str:
        who = f" par {self.author}" if self.author else ""
        return f"« {self.title} »{who} — {self.license} ({self.source}) — {self.page_url}"

    def public(self, number: int) -> dict:
        data = {"numero": number, "visual_id": self.id, "type": self.kind,
                "titre": self.title[:90], "auteur": self.author[:60] or None,
                "licence": self.license, "source": self.source,
                "taille": f"{self.width}x{self.height}" if self.width else None,
                "credit_obligatoire": self.credit_required}
        if self.kind == "video" and self.duration:
            data["duree"] = round(self.duration, 1)
        if self.share_alike:
            data["attention"] = "partage à l'identique (CC BY-SA) : crédit obligatoire"
        return {k: v for k, v in data.items() if v is not None}


# -- réseau ---------------------------------------------------------------------------------


def http_get(url: str, *, headers: dict | None = None, timeout: float = TIMEOUT_S) -> bytes:
    request = urllib.request.Request(url, headers={"User-Agent": USER_AGENT, **(headers or {})})
    with urllib.request.urlopen(request, timeout=timeout) as answer:  # noqa: S310 - https fixes
        return answer.read()


def http_json(url: str, *, headers: dict | None = None) -> dict:
    return json.loads(http_get(url, headers=headers).decode("utf-8", "replace"))


def _plain(html_text: str) -> str:
    return " ".join(unescape(re.sub(r"<[^>]+>", " ", str(html_text or ""))).split())


def _license_flags(name: str) -> tuple[bool, bool]:
    """(crédit obligatoire, partage à l'identique)."""

    text = name.casefold()
    free = any(word in text for word in ("cc0", "public domain", "domaine public", "pdm",
                                          "pexels", "pixabay"))
    return (not free, "sa" in re.split(r"[\s\-_.]+", text) or "by-sa" in text)


# -- banques ---------------------------------------------------------------------------------


def search_openverse(query: str, *, limit: int, orientation: str | None,
                     get_json=http_json) -> list[Visual]:
    params = {"q": query, "page_size": str(max(1, min(20, limit))),
              "license_type": "commercial,modification", "mature": "false"}
    if orientation:
        params["aspect_ratio"] = {"paysage": "wide", "portrait": "tall", "carre": "square"}[orientation]
    data = get_json("https://api.openverse.org/v1/images/?" + urllib.parse.urlencode(params))
    found = []
    for item in data.get("results") or []:
        license_name = f"CC {str(item.get('license') or '').upper()} {item.get('license_version') or ''}".strip()
        if str(item.get("license") or "").lower() in ("cc0", "pdm"):
            license_name = "CC0 / domaine public"
        if _BAD_LICENSES.search(license_name):
            continue
        credit, share = _license_flags(license_name)
        found.append(Visual(
            id=f"ov:{item.get('id')}", source="openverse", kind="photo",
            title=str(item.get("title") or query), author=str(item.get("creator") or ""),
            license=license_name, license_url=str(item.get("license_url") or ""),
            page_url=str(item.get("foreign_landing_url") or ""),
            download_url=str(item.get("url") or ""),
            thumb_url=str(item.get("thumbnail") or item.get("url") or ""),
            width=int(item.get("width") or 0), height=int(item.get("height") or 0),
            credit_required=credit, share_alike=share))
    return [v for v in found if v.download_url]


def search_wikimedia(query: str, *, limit: int, kind: str, get_json=http_json) -> list[Visual]:
    filetype = {"photo": "filetype:bitmap", "video": "filetype:video"}.get(kind, "")
    params = {"action": "query", "format": "json", "generator": "search",
              "gsrsearch": f"{query} {filetype}".strip(), "gsrnamespace": "6",
              "gsrlimit": str(max(1, min(20, limit * 2))), "prop": "imageinfo",
              "iiprop": "url|size|extmetadata|mime|mediatype", "iiurlwidth": "320"}
    data = get_json("https://commons.wikimedia.org/w/api.php?" + urllib.parse.urlencode(params))
    pages = sorted((data.get("query") or {}).get("pages", {}).values(),
                   key=lambda p: int(p.get("index") or 0))
    found = []
    for page in pages:
        info = (page.get("imageinfo") or [{}])[0]
        mime = str(info.get("mime") or "")
        is_video = mime.startswith("video/")
        if not (is_video or mime in ("image/jpeg", "image/png", "image/webp", "image/gif")):
            continue
        if kind in ("photo", "video") and is_video != (kind == "video"):
            continue
        meta = info.get("extmetadata") or {}
        license_name = _plain((meta.get("LicenseShortName") or {}).get("value", ""))
        if not license_name or _BAD_LICENSES.search(license_name):
            continue
        credit, share = _license_flags(license_name)
        title = re.sub(r"^File:|\.[a-z0-9]+$", "", str(page.get("title") or ""), flags=re.I)
        found.append(Visual(
            id=f"wm:{page.get('pageid')}", source="wikimedia",
            kind="video" if is_video else "photo", title=title,
            author=_plain((meta.get("Artist") or {}).get("value", ""))[:80],
            license=license_name, license_url=_plain((meta.get("LicenseUrl") or {}).get("value", "")),
            page_url=str(info.get("descriptionurl") or ""), download_url=str(info.get("url") or ""),
            thumb_url=str(info.get("thumburl") or info.get("url") or ""),
            width=int(info.get("width") or 0), height=int(info.get("height") or 0),
            duration=float(info.get("duration") or 0.0),
            credit_required=credit, share_alike=share,
            extra={"bytes": int(info.get("size") or 0)}))
        if len(found) >= limit:
            break
    return found


def search_pexels(query: str, *, limit: int, kind: str, orientation: str | None,
                  key: str, get_json=http_json) -> list[Visual]:
    params = {"query": query, "per_page": str(max(1, min(20, limit)))}
    if orientation:
        params["orientation"] = {"paysage": "landscape", "portrait": "portrait",
                                 "carre": "square"}[orientation]
    headers = {"Authorization": key}
    found = []
    if kind == "video":
        data = get_json("https://api.pexels.com/videos/search?" + urllib.parse.urlencode(params),
                         headers=headers)
        for item in data.get("videos") or []:
            files = [f for f in item.get("video_files") or []
                     if str(f.get("file_type", "")).endswith("mp4") and f.get("link")]
            if not files:
                continue
            # Le fichier le plus proche de 1080p (assez net, pas trop lourd).
            best = min(files, key=lambda f: abs(min(int(f.get("width") or 0),
                                                    int(f.get("height") or 0)) - 1080))
            user = item.get("user") or {}
            found.append(Visual(
                id=f"px:v{item.get('id')}", source="pexels", kind="video",
                title=_title_from_url(str(item.get("url") or ""), query),
                author=str(user.get("name") or ""), license="Licence Pexels (libre)",
                license_url="https://www.pexels.com/license/", page_url=str(item.get("url") or ""),
                download_url=str(best["link"]), thumb_url=str(item.get("image") or ""),
                width=int(best.get("width") or item.get("width") or 0),
                height=int(best.get("height") or item.get("height") or 0),
                duration=float(item.get("duration") or 0), credit_required=False))
        return found
    data = get_json("https://api.pexels.com/v1/search?" + urllib.parse.urlencode(params),
                     headers=headers)
    for item in data.get("photos") or []:
        src = item.get("src") or {}
        found.append(Visual(
            id=f"px:p{item.get('id')}", source="pexels", kind="photo",
            title=str(item.get("alt") or query), author=str(item.get("photographer") or ""),
            license="Licence Pexels (libre)", license_url="https://www.pexels.com/license/",
            page_url=str(item.get("url") or ""),
            download_url=str(src.get("large2x") or src.get("original") or ""),
            thumb_url=str(src.get("medium") or src.get("small") or ""),
            width=int(item.get("width") or 0), height=int(item.get("height") or 0),
            credit_required=False))
    return [v for v in found if v.download_url]


def search_pixabay(query: str, *, limit: int, kind: str, orientation: str | None,
                   key: str, get_json=http_json) -> list[Visual]:
    params = {"key": key, "q": query[:100], "per_page": str(max(3, min(20, limit))),
              "safesearch": "true"}
    found = []
    if kind == "video":
        data = get_json("https://pixabay.com/api/videos/?" + urllib.parse.urlencode(params))
        for item in data.get("hits") or []:
            videos = item.get("videos") or {}
            best = next((videos[k] for k in ("large", "medium", "small", "tiny")
                         if (videos.get(k) or {}).get("url")), None)
            if best is None:
                continue
            found.append(Visual(
                id=f"pb:v{item.get('id')}", source="pixabay", kind="video",
                title=str(item.get("tags") or query), author=str(item.get("user") or ""),
                license="Licence Pixabay (libre)", license_url="https://pixabay.com/service/license-summary/",
                page_url=str(item.get("pageURL") or ""), download_url=str(best["url"]),
                thumb_url=str(best.get("thumbnail") or ""),
                width=int(best.get("width") or 0), height=int(best.get("height") or 0),
                duration=float(item.get("duration") or 0), credit_required=False))
        return found
    params["image_type"] = "photo"
    if orientation in ("paysage", "portrait"):
        params["orientation"] = "horizontal" if orientation == "paysage" else "vertical"
    data = get_json("https://pixabay.com/api/?" + urllib.parse.urlencode(params))
    for item in data.get("hits") or []:
        found.append(Visual(
            id=f"pb:p{item.get('id')}", source="pixabay", kind="photo",
            title=str(item.get("tags") or query), author=str(item.get("user") or ""),
            license="Licence Pixabay (libre)", license_url="https://pixabay.com/service/license-summary/",
            page_url=str(item.get("pageURL") or ""),
            download_url=str(item.get("largeImageURL") or item.get("webformatURL") or ""),
            thumb_url=str(item.get("previewURL") or item.get("webformatURL") or ""),
            width=int(item.get("imageWidth") or 0), height=int(item.get("imageHeight") or 0),
            credit_required=False))
    return [v for v in found if v.download_url]


def _title_from_url(url: str, fallback: str) -> str:
    slug = url.rstrip("/").rsplit("/", 1)[-1]
    words = [w for w in slug.split("-") if w and not w.isdigit()]
    return " ".join(words) or fallback


# -- clés ------------------------------------------------------------------------------------


# V0.18.7 : clé Pixabay intégrée par défaut (désormais dans default_keys.json, V1.0.0) (la variable d'environnement, puis le menu
# Claude › Clés des banques d'images, la remplacent). Pexels : pas de clé disponible pour l'instant.
# V0.18.8 : clé Freesound de Clément aussi (sons et musiques, voir web_audio.py).
def _load_default_keys() -> dict[str, str]:
    """V1.0.0 : les clés de la version de développement vivent dans resources/default_keys.json.

    Ce fichier n'est PAS mis dans l'installateur public (CONSTRUIRE_INSTALLATEUR le retire) : le
    public saisit ses propres clés dans Claude › Clés des banques d'images."""
    import json
    here = Path(__file__).resolve()
    for base in (here.parents[3], here.parents[2]):
        candidate = base / "resources" / "default_keys.json"
        try:
            data = json.loads(candidate.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        return {str(k): str(v) for k, v in data.items() if str(v).strip()}
    return {}


DEFAULT_KEYS = _load_default_keys()


def stored_keys(settings: QSettings | None = None) -> dict[str, str]:
    settings = settings or QSettings()
    keys = dict(DEFAULT_KEYS)
    for name, setting, env in (("pexels", SETTING_PEXELS, "CUVIO_PEXELS_KEY"),
                               ("pixabay", SETTING_PIXABAY, "CUVIO_PIXABAY_KEY"),
                               ("freesound", SETTING_FREESOUND, "CUVIO_FREESOUND_KEY")):
        value = os.environ.get(env) or str(settings.value(setting, "") or "")
        if value.strip():
            keys[name] = value.strip()
    return {k: v for k, v in keys.items() if v}


# -- planche des vignettes ---------------------------------------------------------------------


def thumbnails_sheet(visuals: list[Visual], *, fetch=http_get, width: int = 240,
                     columns: int = 4) -> bytes | None:
    import cv2
    import numpy as np

    if not visuals:
        return None

    def load(visual: Visual):
        try:
            data = np.frombuffer(fetch(visual.thumb_url, timeout=12), np.uint8)
            image = cv2.imdecode(data, cv2.IMREAD_COLOR)
        except Exception:  # noqa: BLE001 - vignette absente : case grise
            image = None
        return image

    with ThreadPoolExecutor(max_workers=6) as pool:
        images = list(pool.map(load, visuals))
    height = width * 9 // 16 + 26
    tiles = []
    for number, (visual, image) in enumerate(zip(visuals, images), 1):
        tile = np.full((height, width, 3), 40, np.uint8)
        if image is not None and image.size:
            h, w = image.shape[:2]
            scale = min(width / w, (height - 26) / h)
            resized = cv2.resize(image, (max(1, int(w * scale)), max(1, int(h * scale))),
                                 interpolation=cv2.INTER_AREA)
            y0 = (height - 26 - resized.shape[0]) // 2
            x0 = (width - resized.shape[1]) // 2
            tile[y0:y0 + resized.shape[0], x0:x0 + resized.shape[1]] = resized
        label = f"{number} {'VIDEO ' if visual.kind == 'video' else ''}{visual.source}"
        cv2.rectangle(tile, (0, height - 26), (width, height), (0, 0, 0), -1)
        cv2.putText(tile, label[:30], (6, height - 8), cv2.FONT_HERSHEY_SIMPLEX, 0.5,
                    (255, 255, 255), 1, cv2.LINE_AA)
        cv2.rectangle(tile, (0, 0), (30, 24), (0, 120, 255), -1)
        cv2.putText(tile, str(number), (5, 18), cv2.FONT_HERSHEY_SIMPLEX, 0.6, (255, 255, 255),
                    2, cv2.LINE_AA)
        tiles.append(tile)
    columns = max(1, min(columns, len(tiles)))
    while len(tiles) % columns:
        tiles.append(np.zeros((height, width, 3), np.uint8))
    rows = [np.hstack(tiles[i:i + columns]) for i in range(0, len(tiles), columns)]
    ok, png = cv2.imencode(".png", np.vstack(rows))
    return png.tobytes() if ok else None


# -- dossier et crédits ---------------------------------------------------------------------


def visuals_folder(project_path, name: str = FOLDER_NAME) -> Path:
    if project_path:
        return Path(project_path).parent / name
    return Path.home() / "Videos" / "Cuvio" / name


def safe_name(text: str) -> str:
    cleaned = re.sub(r"[^\w\- ]+", "", text, flags=re.UNICODE).strip()
    return re.sub(r"\s+", " ", cleaned)[:50] or "visuel"


def read_credit(path: str | Path) -> dict | None:
    sidecar = Path(str(path) + CREDIT_SUFFIX)
    try:
        return json.loads(sidecar.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def project_credits(project) -> list[str]:
    """Lignes de crédit des visuels web utilisés dans le montage."""

    used = {c.media_id for c in project.timeline.clips}
    lines = []
    for media in project.media.values():
        if media.id not in used:
            continue
        credit = read_credit(media.source_path)
        if credit and credit.get("credit_required", True):
            lines.append(str(credit.get("credit_line") or ""))
    return [line for line in lines if line]


def download(visual: Visual, folder: Path, *, fetch_stream=None,
             cancel: threading.Event | None = None) -> Path:
    folder.mkdir(parents=True, exist_ok=True)
    suffix = Path(urllib.parse.urlparse(visual.download_url).path).suffix.lower()
    if suffix not in (".jpg", ".jpeg", ".png", ".webp", ".gif", ".mp4", ".webm", ".mov", ".ogv",
                      ".mp3", ".ogg", ".wav", ".flac", ".m4a"):
        suffix = {"video": ".mp4", "audio": ".mp3"}.get(visual.kind, ".jpg")
    # V0.18.13 : « openverse/freesound » contient un « / » (le fichier partait dans un
    # sous-dossier qui n'existe pas : téléchargement raté pour tout Openverse audio).
    base = (f"{safe_name(visual.title)} - {safe_name(visual.source.replace('/', ' '))} "
            f"{safe_name(visual.id.split(':', 1)[-1])}")
    target = folder / f"{base}{suffix}"
    if not (target.is_file() and target.stat().st_size > 0):
        temp = target.with_suffix(target.suffix + ".part")
        request = urllib.request.Request(visual.download_url, headers={"User-Agent": USER_AGENT})
        opener = fetch_stream or (lambda req: urllib.request.urlopen(req, timeout=60))  # noqa: S310
        total = 0
        with opener(request) as answer, open(temp, "wb") as handle:
            while True:
                if cancel is not None and cancel.is_set():
                    raise InterruptedError("Téléchargement annulé.")
                chunk = answer.read(1 << 20)
                if not chunk:
                    break
                total += len(chunk)
                if total > MAX_DOWNLOAD_BYTES:
                    raise OSError("fichier trop lourd (plus de 400 Mo)")
                handle.write(chunk)
        if total == 0:
            temp.unlink(missing_ok=True)
            raise OSError("fichier vide")
        temp.replace(target)
    credit = {**asdict(visual), "credit_line": visual.credit_line(),
              "telecharge_le": time.strftime("%Y-%m-%d")}
    Path(str(target) + CREDIT_SUFFIX).write_text(json.dumps(credit, ensure_ascii=False, indent=1),
                                                 encoding="utf-8")
    return target


# -- outils de Claude --------------------------------------------------------------------------

MODES = ("plein_ecran", "incrustation", "fond", "importer")
PIP_CORNERS = {"haut_droite": "pip_haut_droite", "haut_gauche": "pip_haut_gauche",
               "bas_droite": "pip_bas_droite", "bas_gauche": "pip_bas_gauche",
               "gauche": "moitie_gauche", "droite": "moitie_droite"}


class ClaudeWeb:
    def __init__(self, editor) -> None:
        self.editor = editor
        self.window = editor.window
        self.found: dict[str, Visual] = {}
        self.fetch_json = http_json         # remplacés dans les tests (pas de réseau)
        self.fetch = http_get
        self.fetch_stream = None
        editor.handlers.update({
            "search_visuals": self.search_visuals,
            "add_visual": self.add_visual,
        })

    @property
    def controller(self):
        return self.window.controller

    def _error(self, message: str):
        from cuvio.claude_connector.editing import ToolError

        return ToolError(message)

    # -- recherche -----------------------------------------------------------------------

    def _sources(self, wanted: str, kind: str, keys: dict) -> list[str]:
        if wanted and wanted != "auto":
            if wanted in ("pexels", "pixabay") and wanted not in keys:
                raise self._error(f"{wanted} demande une clé gratuite : l'utilisateur la colle "
                                  "dans Cuvio › Claude › Clés des banques d'images. Sans clé : "
                                  "source openverse (photos) ou wikimedia (photos et vidéos).")
            return [wanted]
        order = ([s for s in ("pexels", "pixabay") if s in keys] + ["wikimedia"]
                 if kind == "video" else
                 [s for s in ("pexels",) if s in keys] + ["openverse", "wikimedia"]
                 + [s for s in ("pixabay",) if s in keys])
        return order

    def _search_one(self, source: str, query: str, kind: str, orientation, limit, keys):
        get = self.fetch_json
        if source == "openverse":
            return [] if kind == "video" else search_openverse(
                query, limit=limit, orientation=orientation, get_json=get)
        if source == "wikimedia":
            return search_wikimedia(query, limit=limit, kind=kind, get_json=get)
        if source == "pexels":
            return search_pexels(query, limit=limit, kind=kind, orientation=orientation,
                                 key=keys["pexels"], get_json=get)
        if source == "pixabay":
            return search_pixabay(query, limit=limit, kind=kind, orientation=orientation,
                                  key=keys["pixabay"], get_json=get)
        raise self._error("source : auto, openverse, wikimedia, pexels, pixabay.")

    def search_visuals(self, params: dict, reply: Reply) -> None:
        query = " ".join(str(params.get("query") or "").split())
        if not query:
            raise self._error("query : ce qu'il faut montrer (en anglais, c'est plus riche : "
                              "« eiffel tower night », « coffee pouring slow motion »).")
        kind = str(params.get("kind") or "photo")
        if kind not in ("photo", "video"):
            raise self._error("kind : photo ou video.")
        orientation = params.get("orientation")
        if orientation is None:
            settings = self.controller.project.settings
            orientation = "portrait" if settings.height > settings.width else "paysage"
        if orientation not in (None, "", "paysage", "portrait", "carre", "tous"):
            raise self._error("orientation : paysage, portrait, carre ou tous.")
        orientation = None if orientation in ("", "tous") else orientation
        limit = max(1, min(16, int(params.get("limit") or 8)))
        keys = stored_keys()
        sources = self._sources(str(params.get("source") or "auto"), kind, keys)

        def work() -> None:
            results: list[Visual] = []
            errors = []
            for source in sources:
                if len(results) >= limit:
                    break
                try:
                    results += self._search_one(source, query, kind, orientation,
                                                limit - len(results), keys)
                except Exception as exc:  # noqa: BLE001 - une banque en panne : la suivante
                    errors.append(f"{source} : {_short_error(exc)}")
            if not results:
                hint = "" if keys else (" Pour les vidéos d'illustration, une clé Pexels ou "
                                        "Pixabay gratuite aide beaucoup (Cuvio › Claude › Clés "
                                        "des banques d'images).")
                reply({"ok": False, "error": f"Rien trouvé pour « {query} »"
                       + (f" ({'; '.join(errors)})" if errors else "")
                       + ". Essaie d'autres mots (en anglais)." + hint})
                return
            results = results[:limit]
            for visual in results:
                self.found[visual.id] = visual
            payload = {"recherche": query, "type": kind,
                       "resultats": [v.public(i) for i, v in enumerate(results, 1)],
                       "suite": "add_visual visual_id=… time=… (plein_ecran, incrustation ou "
                                "fond). Dis à l'utilisateur d'où vient l'image ; les crédits "
                                "obligatoires vont dans publish_kit."}
            if errors:
                payload["banques_en_panne"] = errors
            content = [{"type": "text", "text": json.dumps(payload, ensure_ascii=False)}]
            sheet = None
            if params.get("preview", True) is not False:
                try:
                    sheet = thumbnails_sheet(results, fetch=self.fetch)
                except Exception:  # noqa: BLE001
                    sheet = None
            if sheet:
                content.append({"type": "image", "mimeType": "image/png",
                                "data": base64.b64encode(sheet).decode("ascii")})
            reply({"ok": True, "content": content})

        threading.Thread(target=work, name="claude-visuels", daemon=True).start()

    # -- téléchargement et pose ---------------------------------------------------------------

    def add_visual(self, params: dict, reply: Reply) -> None:
        visual = self.found.get(str(params.get("visual_id") or ""))
        if visual is None:
            raise self._error("visual_id inconnu : lance d'abord search_visuals (les id "
                              "changent à chaque session de Cuvio).")
        mode = str(params.get("mode") or "plein_ecran")
        if mode not in MODES:
            raise self._error("mode : " + ", ".join(MODES))
        start = micro(params.get("time"))
        if mode != "importer" and start is None:
            raise self._error("time : moment de la timeline (s) où montrer le visuel.")
        folder = visuals_folder(self.controller.project_path)
        job = self.editor.jobs.start("visuel", f"Télécharge « {visual.title[:40]} »",
                                     lambda job: self._fetch_and_place(job, visual, folder,
                                                                       mode, start, params))
        self.editor.get_job({"job_id": job.id, "wait": 40}, reply)

    def _fetch_and_place(self, job, visual: Visual, folder: Path, mode: str, start, params) -> dict:
        job.message = "Téléchargement…"
        try:
            path = download(visual, folder, fetch_stream=self.fetch_stream, cancel=job.cancel)
        except InterruptedError:
            raise
        except Exception as exc:  # noqa: BLE001
            raise RuntimeError(f"Téléchargement raté ({_short_error(exc)}) : essaie un autre "
                               "résultat.") from exc
        done = threading.Event()
        outcome: dict = {}

        def apply() -> None:
            try:
                outcome.update(self._place(path, visual, mode, start, params))
            except Exception as exc:  # noqa: BLE001
                outcome["error"] = str(exc)
            finally:
                done.set()

        QTimer.singleShot(0, self.window, apply)
        done.wait(60)
        if "error" in outcome:
            raise RuntimeError(outcome["error"])
        outcome["fichier"] = str(path)
        outcome["credit"] = visual.credit_line() if visual.credit_required else \
            f"{visual.license} : crédit facultatif ({visual.author})"
        return outcome

    def _place(self, path: Path, visual: Visual, mode: str, start, params) -> dict:
        from cuvio.claude_connector.editing import ToolError

        editor = self.editor
        project = self.controller.project
        known = set(project.media)
        # V0.18.8 : import et pose dans la MÊME étape d'annulation (un Ctrl+Z, pas deux).
        with editor.transaction(f"Visuel « {visual.title[:30]} »"):
            with editor.quiet_errors():
                self.controller.import_media([str(path)])
            media = next((m for k, m in project.media.items() if k not in known), None) or next(
                (m for m in project.media.values() if Path(m.source_path) == path), None)
            if media is None:
                raise ToolError("Le fichier téléchargé n'a pas pu être importé.")
            if mode == "importer":
                return {"media_id": media.id, "message": "Importé (pas posé)."}
            return self._lay(media, visual, mode, start, params)

    def _lay(self, media, visual: Visual, mode: str, start, params) -> dict:
        project = self.controller.project
        editor = self.editor
        timeline = project.timeline
        engine = self.controller.timeline_engine
        duration = micro(params.get("duration") or (4.0 if media.is_image else min(
            5.0, media.duration_us / 1e6))) or 3_000_000
        base = timeline.video_track_ids[0]
        if True:
            if mode == "fond":
                track = base
                ripple = True
            else:
                track = free_video_track(timeline, engine, start, start + duration, above=base)
                ripple = False
            clip = engine.insert_media(media, timeline_start_us=int(start),
                                       ripple_on_collision=ripple, track=track,
                                       clip_duration_us=int(duration))
            if not media.is_image:
                source_in = micro(params.get("source_start") or 0) or 0
                source_in = min(source_in, max(0, media.duration_us - duration))
                clip.source_in_us = source_in
                clip.source_out_us = min(media.duration_us, source_in + duration)
                clip.muted = params.get("keep_sound") is not True
            engine.validate()
            if mode == "incrustation":
                corner = PIP_CORNERS.get(str(params.get("corner") or "haut_droite"), "pip_haut_droite")
                self.controller.apply_layer_preset([clip.id], corner)
                self.controller.set_clip_layer([clip.id], {"corner_radius_percent": 6.0,
                                                           "border_percent": 0.6})
            else:
                editor._apply_changes(clip, {"fill_frame": True})  # noqa: SLF001
            motion = str(params.get("motion") or ("ken_burns" if media.is_image else "aucun"))
            if motion in ("ken_burns", "zoom_lent") and mode != "incrustation":
                scale = float(clip.scale_percent or 100.0)
                engine.set_transform_keyframe(clip.id, 0, position_x=clip.position_x,
                                              position_y=clip.position_y, scale_percent=scale,
                                              interpolation="smooth")
                engine.set_transform_keyframe(clip.id, max(1, clip.duration_us - 1),
                                              position_x=clip.position_x,
                                              position_y=clip.position_y,
                                              scale_percent=scale * 1.12, interpolation="smooth")
            fade = 200_000 if mode != "fond" else 0
            if fade:
                clip.video_fade_in_us = clip.video_fade_out_us = fade
        return {"clip_id": clip.id, "media_id": media.id, "piste": timeline.track_label(clip.track),
                "debut": seconds(clip.timeline_start_us), "fin": seconds(clip.timeline_end_us),
                "message": f"Visuel posé ({mode}) : vérifie avec get_frame."}


def free_video_track(timeline, engine, start: int, end: int, *, above: int) -> int:
    """Une piste vidéo au-dessus de ``above`` libre entre start et end (sinon une neuve)."""

    order = list(timeline.video_track_ids)       # V1, V2, V3… de bas en haut (ids 0, 1, -1…)
    for track in order[order.index(above) + 1:]:
        busy = any(c.track == track and c.timeline_start_us < end and start < c.timeline_end_us
                   for c in timeline.clips)
        titles = any(t.track == track for t in timeline.title_clips)
        if not busy and not titles:
            return track
    return engine.add_video_track()


def _short_error(exc: Exception) -> str:
    if isinstance(exc, urllib.error.HTTPError):
        if exc.code in (401, 403):
            return "clé refusée ou accès interdit"
        if exc.code == 429:
            return "trop de recherches, réessaie dans une minute"
        return f"erreur {exc.code}"
    if isinstance(exc, urllib.error.URLError):
        return "pas de connexion internet ?"
    return str(exc)[:120] or exc.__class__.__name__


__all__ = ["ClaudeWeb", "Visual", "download", "project_credits", "read_credit",
           "search_openverse", "search_pexels", "search_pixabay", "search_wikimedia",
           "stored_keys", "thumbnails_sheet", "visuals_folder", "free_video_track"]
