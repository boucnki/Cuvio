"""Claude va chercher des sons et des musiques libres sur internet (V0.18.8).

Demande de Clément après le test de la V0.18.7 : « rajouter une API pour aller
chercher de la musique et des sons ». Pixabay n'a pas d'API pour l'audio (images
et vidéos seulement) ; on utilise :

- **Freesound** (bruitages, ambiances, boucles ; clé de Clément intégrée, menu
  Claude › Clés des banques d'images pour la changer). On télécharge l'aperçu
  MP3 haute qualité, le fichier d'origine demandant une connexion OAuth ;
- **Openverse** (musiques Jamendo, sons Freesound et Wikimedia, sans clé).

Mêmes règles que les visuels : licences qui permettent de modifier et de
publier une vidéo monétisée seulement (pas de NC, ND ni Sampling+), fichier
rangé dans « Sons web » à côté du projet avec son crédit (``.credit.json``),
repris par ``publish_kit``.
"""

from __future__ import annotations

import json
import re
import threading
import urllib.parse

from PySide6.QtCore import QTimer

from cuvio.claude_connector.tools import Reply, micro, seconds
from cuvio.claude_connector.web_visuals import (
    _BAD_LICENSES,
    Visual,
    _license_flags,
    _short_error,
    download,
    http_json,
    stored_keys,
    visuals_folder,
)

FOLDER_NAME = "Sons web"
KINDS = ("son", "musique")


def _cc_from_url(url: str) -> str:
    text = str(url or "").lower()
    if "zero" in text or "publicdomain" in text:
        return "CC0 / domaine public"
    match = re.search(r"licenses/([a-z\-+]+)/(\d(?:\.\d)?)", text)
    if match:
        return f"CC {match.group(1).upper()} {match.group(2)}"
    if "sampling" in text:
        return "Sampling+"
    return str(url or "licence inconnue")


def _keep(license_name: str) -> bool:
    return not (_BAD_LICENSES.search(license_name) or "sampling" in license_name.lower()
                or "inconnue" in license_name)


def search_freesound(query: str, *, limit: int, kind: str, key: str, min_s=None, max_s=None,
                     get_json=http_json) -> list[Visual]:
    low = 0.0 if min_s is None else float(min_s)
    high = (12.0 if kind == "son" else 900.0) if max_s is None else float(max_s)
    if kind == "musique" and min_s is None:
        low = 20.0
    params = {"query": query, "token": key, "page_size": str(max(1, min(30, limit * 2))),
              "fields": "id,name,username,license,duration,previews,tags,url,description",
              "filter": f"duration:[{low:g} TO {high:g}]"}
    if kind == "musique":
        params["filter"] += " tag:music"
    data = get_json("https://freesound.org/apiv2/search/text/?" + urllib.parse.urlencode(params))
    found = []
    for item in data.get("results") or []:
        license_name = _cc_from_url(item.get("license"))
        if not _keep(license_name):
            continue
        previews = item.get("previews") or {}
        url = previews.get("preview-hq-mp3") or previews.get("preview-lq-mp3")
        if not url:
            continue
        credit, share = _license_flags(license_name)
        found.append(Visual(
            id=f"fs:{item.get('id')}", source="freesound", kind="audio",
            title=re.sub(r"\.(wav|mp3|aiff?|flac|ogg|m4a)$", "", str(item.get("name") or query),
                         flags=re.IGNORECASE),
            author=str(item.get("username") or ""), license=license_name,
            license_url=str(item.get("license") or ""), page_url=str(item.get("url") or ""),
            download_url=str(url), thumb_url="", duration=float(item.get("duration") or 0),
            credit_required=credit, share_alike=share,
            extra={"tags": list(item.get("tags") or [])[:8],
                   "description": " ".join(str(item.get("description") or "").split())[:140]}))
        if len(found) >= limit:
            break
    return found


def search_openverse_audio(query: str, *, limit: int, kind: str, min_s=None, max_s=None,
                           get_json=http_json) -> list[Visual]:
    params = {"q": query, "page_size": str(max(1, min(20, limit * 2))),
              "license_type": "commercial,modification", "mature": "false",
              "category": "music" if kind == "musique" else "sound_effect"}
    data = get_json("https://api.openverse.org/v1/audio/?" + urllib.parse.urlencode(params))
    if not (data.get("results") or []) and kind == "son":
        params.pop("category")           # V0.18.10 : sans catégorie, plus de réponses
        data = get_json("https://api.openverse.org/v1/audio/?" + urllib.parse.urlencode(params))
    found = []
    for item in data.get("results") or []:
        license_name = f"CC {str(item.get('license') or '').upper()} {item.get('license_version') or ''}".strip()
        if str(item.get("license") or "").lower() in ("cc0", "pdm"):
            license_name = "CC0 / domaine public"
        if not _keep(license_name) or not item.get("url"):
            continue
        duration = float(item.get("duration") or 0) / 1000.0
        if (min_s is not None and duration and duration < float(min_s)) or \
                (max_s is not None and duration and duration > float(max_s)):
            continue
        credit, share = _license_flags(license_name)
        found.append(Visual(
            id=f"ova:{item.get('id')}", source=f"openverse/{item.get('source') or '?'}",
            kind="audio", title=str(item.get("title") or query),
            author=str(item.get("creator") or ""), license=license_name,
            license_url=str(item.get("license_url") or ""),
            page_url=str(item.get("foreign_landing_url") or ""),
            download_url=str(item.get("url")), thumb_url="", duration=duration,
            credit_required=credit, share_alike=share,
            extra={"tags": [str(t.get("name") if isinstance(t, dict) else t)
                            for t in (item.get("tags") or [])][:8],
                   "genres": list(item.get("genres") or [])[:4]}))
        if len(found) >= limit:
            break
    return found


def _error_detail(exc: Exception) -> str:
    """Code HTTP et message de Freesound (« Invalid token »…), pour comprendre un refus."""

    import urllib.error

    if isinstance(exc, urllib.error.HTTPError):
        try:
            body = exc.read().decode("utf-8", "replace")
            try:
                body = str(json.loads(body).get("detail") or body)
            except ValueError:
                pass
        except Exception:  # noqa: BLE001
            body = ""
        return f"HTTP {exc.code}" + (f" : {' '.join(body.split())[:120]}" if body else "")
    return _short_error(exc)


def freesound_keys(keys: dict) -> list[str]:
    """Clé du menu / de l'environnement d'abord, puis la clé intégrée (une clé du menu
    refusée ne doit pas empêcher la clé intégrée de servir)."""

    from cuvio.claude_connector.web_visuals import DEFAULT_KEYS

    found = []
    for key in (keys.get("freesound"), DEFAULT_KEYS.get("freesound")):
        key = str(key or "").strip().strip('"\'')
        if key and key not in found:
            found.append(key)
    return found


def search_freesound_any(query: str, *, keys: list[str], get_json=http_json, **kwargs):
    import urllib.error

    last: Exception | None = None
    for key in keys:
        try:
            return search_freesound(query, key=key, get_json=get_json, **kwargs)
        except urllib.error.HTTPError as exc:
            if exc.code not in (401, 403):
                raise
            last = exc
    if last is not None:
        raise RuntimeError(
            f"clé Freesound refusée ({_error_detail(last)}). Dans Freesound › API credentials, "
            "la clé à copier est le « Client secret » (40 caractères), pas le « Client id ».")
    raise RuntimeError("aucune clé Freesound")


def bank_order(kind: str, keys: dict, wanted: str = "auto") -> list[str]:
    """Banques à interroger : Freesound d'abord pour un son, Openverse (Jamendo)
    d'abord pour une musique. La clé intégrée suffit pour Freesound."""

    if wanted in ("freesound", "openverse"):
        return [wanted]
    has_freesound = bool(freesound_keys(keys))
    if kind == "son":
        return (["freesound"] if has_freesound else []) + ["openverse"]
    return ["openverse"] + (["freesound"] if has_freesound else [])


def search_banks(query: str, *, kind: str, limit: int, keys: dict, sources=None,
                 min_s=None, max_s=None, get_json=http_json):
    """V0.18.13 : recherche commune à Claude et à l'onglet Sons. Rend
    (résultats, erreurs) ; une banque en panne n'empêche pas les autres."""

    results: list[Visual] = []
    errors: list[str] = []
    for source in sources or bank_order(kind, keys):
        if len(results) >= limit:
            break
        try:
            if source == "freesound":
                results += search_freesound_any(
                    query, limit=limit - len(results), kind=kind,
                    keys=freesound_keys(keys), min_s=min_s, max_s=max_s, get_json=get_json)
            else:
                results += search_openverse_audio(query, limit=limit - len(results),
                                                  kind=kind, min_s=min_s, max_s=max_s,
                                                  get_json=get_json)
        except Exception as exc:  # noqa: BLE001 - une banque en panne : la suivante
            errors.append(f"{source} : "
                          f"{exc if isinstance(exc, RuntimeError) else _error_detail(exc)}")
    return results, errors


def public_audio(sound: Visual, number: int) -> dict:
    data = {"numero": number, "audio_id": sound.id, "titre": sound.title[:90],
            "duree": round(sound.duration, 1) if sound.duration else None,
            "auteur": sound.author[:60] or None, "licence": sound.license,
            "source": sound.source, "credit_obligatoire": sound.credit_required,
            "mots_cles": sound.extra.get("tags") or None,
            "genres": sound.extra.get("genres") or None,
            "description": sound.extra.get("description") or None}
    if sound.share_alike:
        data["attention"] = "partage à l'identique (CC BY-SA) : crédit obligatoire"
    return {k: v for k, v in data.items() if v not in (None, [], "")}


class ClaudeWebAudio:
    def __init__(self, editor) -> None:
        self.editor = editor
        self.window = editor.window
        self.found: dict[str, Visual] = {}
        self.fetch_json = http_json        # remplacés dans les tests (pas de réseau)
        self.fetch_stream = None
        editor.handlers.update({"search_audio": self.search_audio,
                                "add_audio": self.add_audio})
        # V0.18.10 : une conversation de Claude qui n'a pas reçu les nouveaux outils
        # (liste d'outils périmée) garde ses anciens outils : add_sound / add_music
        # acceptent donc aussi un audio_id, et search_sounds cherche aussi en ligne.
        for name, role in (("add_sound", "son"), ("add_music", "musique")):
            original = editor.handlers.get(name)
            if original is not None:
                editor.handlers[name] = self._wrap_add(original, role)

    def _wrap_add(self, original, role: str):
        def handler(params: dict, reply: Reply) -> None:
            audio_id = str(params.get("audio_id") or "")
            if audio_id and audio_id in self.found:
                extra = dict(params)
                extra["as"] = role
                if extra.get("time") is None:
                    extra["time"] = params.get("start", 0 if role == "musique" else None)
                self.add_audio(extra, reply)
                return
            original(params, reply)

        return handler

    def wrap_search_sounds(self, original):
        """search_sounds : sons de Cuvio + résultats Freesound / Openverse
        (champ ``en_ligne``, avec des audio_id pour add_sound / add_music)."""

        def handler(params: dict, reply: Reply) -> None:
            query = " ".join(str(params.get("query") or "").split())
            if not query or params.get("online") is False:
                original(params, reply)
                return

            def merged(local: dict) -> None:
                if not local.get("ok"):
                    reply(local)
                    return

                def web(answer: dict) -> None:
                    data = dict(local.get("data") or {})
                    if answer.get("ok"):
                        data["en_ligne"] = (answer.get("data") or {}).get("resultats")
                        data["en_ligne_aide"] = ("Sons libres trouvés sur Freesound / Openverse : "
                                                 "add_sound audio_id=… time=… (ou add_music).")
                    else:
                        data["en_ligne_erreur"] = answer.get("error")
                    reply({"ok": True, "data": data})

                try:
                    self.search_audio({"query": query, "kind": params.get("kind") or "son",
                                       "limit": 8}, web)
                except Exception as exc:  # noqa: BLE001 - la recherche en ligne est un bonus
                    web({"ok": False, "error": str(exc)})

            original(params, merged)

        return handler

    @property
    def controller(self):
        return self.window.controller

    def _error(self, message: str):
        from cuvio.claude_connector.editing import ToolError

        return ToolError(message)

    def search_audio(self, params: dict, reply: Reply) -> None:
        query = " ".join(str(params.get("query") or "").split())
        if not query:
            raise self._error("query : le son ou la musique voulue, en anglais (« whoosh », "
                              "« crowd laugh », « lofi chill », « epic orchestral »).")
        kind = str(params.get("kind") or "son")
        if kind not in KINDS:
            raise self._error("kind : son ou musique.")
        limit = max(1, min(20, int(params.get("limit") or 10)))
        keys = stored_keys()
        wanted = str(params.get("source") or "auto")
        if wanted == "freesound" and "freesound" not in keys:
            raise self._error("Freesound demande une clé (Cuvio › Claude › Clés des banques "
                              "d'images). Sans clé : source openverse.")
        if wanted not in ("auto", "freesound", "openverse"):
            raise self._error("source : auto, freesound ou openverse.")
        sources = [wanted] if wanted != "auto" else (
            (["freesound"] if "freesound" in keys else []) + ["openverse"]
            if kind == "son" else
            ["openverse"] + (["freesound"] if "freesound" in keys else []))
        min_s, max_s = params.get("min_duration"), params.get("max_duration")

        def work() -> None:
            results, errors = search_banks(query, kind=kind, limit=limit, keys=keys,
                                           sources=sources, min_s=min_s, max_s=max_s,
                                           get_json=self.fetch_json)
            if not results:
                reply({"ok": False, "error": f"Rien trouvé pour « {query} »"
                       + (f" ({'; '.join(errors)})" if errors else "")
                       + ". Essaie d'autres mots en anglais, ou search_sounds (sons de Cuvio)."})
                return
            for sound in results:
                self.found[sound.id] = sound
            payload = {"recherche": query, "type": kind,
                       "resultats": [public_audio(s, i) for i, s in enumerate(results, 1)],
                       "suite": "Tu ne peux pas écouter : choisis d'après le titre, les mots-clés "
                                "et la durée, puis add_audio audio_id=… time=…. Après la pose, "
                                "listen_audio dit si le niveau va."}
            if errors:
                payload["banques_en_panne"] = errors
            reply({"ok": True, "data": payload})

        threading.Thread(target=work, name="claude-sons-web", daemon=True).start()

    def add_audio(self, params: dict, reply: Reply) -> None:
        sound = self.found.get(str(params.get("audio_id") or ""))
        if sound is None:
            raise self._error("audio_id inconnu : lance d'abord search_audio.")
        role = str(params.get("as") or ("musique" if sound.duration >= 20 else "son"))
        if role not in KINDS + ("importer",):
            raise self._error("as : son, musique ou importer.")
        if role == "son" and params.get("time") is None:
            raise self._error("time : moment de la timeline (s) où poser le son.")
        folder = visuals_folder(self.controller.project_path, FOLDER_NAME)
        fetch_stream = self.fetch_stream

        def work(job) -> dict:
            job.message = "Téléchargement…"
            try:
                path = download(sound, folder, fetch_stream=fetch_stream, cancel=job.cancel)
            except InterruptedError:
                raise
            except Exception as exc:  # noqa: BLE001
                raise RuntimeError(f"Téléchargement raté ({_short_error(exc)}) : essaie un "
                                   "autre résultat.") from exc
            done = threading.Event()
            outcome: dict = {}

            def apply() -> None:
                try:
                    outcome.update(self._place(str(path), role, params))
                except Exception as exc:  # noqa: BLE001
                    outcome["error"] = str(exc)
                finally:
                    done.set()

            QTimer.singleShot(0, self.window, apply)
            done.wait(90)
            if "error" in outcome:
                raise RuntimeError(outcome["error"])
            outcome["fichier"] = str(path)
            outcome["credit"] = sound.credit_line() if sound.credit_required else \
                f"{sound.license} : crédit facultatif ({sound.author})"
            return outcome

        job = self.editor.jobs.start("son_web", f"Télécharge « {sound.title[:40]} »", work)
        self.editor.get_job({"job_id": job.id, "wait": 40}, reply)

    def _place(self, path: str, role: str, params: dict) -> dict:
        from cuvio.claude_connector.editing import ToolError

        editor = self.editor
        answers: list = []
        if role == "musique":
            music = {"path": path, "start": params.get("time", 0)}
            for key in ("volume_db", "track", "loop", "fit_to_edit", "duck", "source_start",
                        "source_end", "fade_in", "fade_out"):
                if params.get(key) is not None:
                    music[key] = params[key]
            editor.add_music(music, answers.append)
        elif role == "son":
            editor.add_sound({"path": path, "time": params["time"],
                              **{k: params[k] for k in ("volume_db", "track", "duration")
                                 if params.get(k) is not None}}, answers.append)
        else:
            editor.import_media({"paths": [path]}, answers.append)
        answer = answers[0] if answers else {"ok": False, "error": "pas de réponse"}
        if not answer.get("ok"):
            raise ToolError(answer.get("error") or "pose impossible")
        data = dict(answer.get("data") or {})
        data.pop("pas_encore_fait", None)
        return data


__all__ = ["ClaudeWebAudio", "bank_order", "search_banks", "search_freesound", "search_openverse_audio", "public_audio",
           "seconds", "micro", "json"]
