"""« Mes styles » (V0.14.4) : enregistrer l'habillage d'un projet et le
réappliquer à un autre.

Un style enregistré regroupe : la piste de sous-titres (style, position,
mots par ligne, animations), le style d'un titre (police, couleurs, contour…),
les effets d'un clip (zooms, censure…) et les réglages de voix propre. Chaque
partie est facultative. Fichier : ``%LOCALAPPDATA%/Cuvio/mes-styles-projet.json``.
"""

from __future__ import annotations

import json
import os
import tempfile
import threading
from copy import deepcopy
from pathlib import Path
from typing import Any

from cuvio.core.models import Project, TimelineClip, TitleClip
from cuvio.core.models.title import TitleStyle
from cuvio.services.user_styles import SAVED_KEYS

MAX_BUNDLES = 60
_LOCK = threading.Lock()


def bundles_path() -> Path:
    override = os.environ.get("CUVIO_MY_STYLES")
    if override:
        return Path(override)
    local = os.environ.get("LOCALAPPDATA", "").strip()
    base = Path(local) / "Cuvio" if local else Path(tempfile.gettempdir()) / "Cuvio"
    return base / "mes-styles-projet.json"


# -- capture -------------------------------------------------------------------------


def capture_bundle(
    project: Project,
    name: str,
    *,
    title: TitleClip | None = None,
    clip: TimelineClip | None = None,
) -> dict[str, Any]:
    """Ce que le projet a d'habillage, en un dictionnaire sérialisable.

    ``title`` : le titre dont on garde le style (sinon le premier du montage) ;
    ``clip`` : le clip dont on garde les effets et la voix (sinon le premier qui
    en a)."""

    bundle: dict[str, Any] = {"name": str(name).strip()[:60] or "Mon style", "version": 1}
    track = project.subtitle_track.to_dict()
    bundle["subtitles"] = {key: deepcopy(track[key]) for key in SAVED_KEYS if key in track}
    for key in ("max_lines", "max_words", "hide_punctuation", "hide_all_punctuation",
                "word_timing_mode"):
        if key in track:
            bundle["subtitles"][key] = deepcopy(track[key])
    chosen_title = title or next(iter(project.timeline.title_clips), None)
    if chosen_title is not None:
        bundle["title_style"] = chosen_title.style.to_dict()
    clips = project.timeline.clips
    effects_clip = clip or next((c for c in clips if c.effects), None)
    if effects_clip is not None and effects_clip.effects:
        bundle["effects"] = [effect.to_dict() for effect in effects_clip.effects]
    voice_clip = clip if (clip is not None and clip.voice_settings) else next(
        (c for c in clips if getattr(c, "voice_enhancement_enabled", False) and c.voice_settings), None)
    if voice_clip is not None:
        bundle["voice"] = deepcopy(voice_clip.voice_settings)
    return bundle


def bundle_summary(bundle: dict[str, Any]) -> str:
    parts = []
    if bundle.get("subtitles"):
        parts.append(f"sous-titres « {bundle['subtitles'].get('style_id', 'clean')} »")
    if bundle.get("title_style"):
        parts.append("style de titre")
    if bundle.get("effects"):
        parts.append(f"{len(bundle['effects'])} effet(s)")
    if bundle.get("voice"):
        parts.append("voix propre")
    return ", ".join(parts) if parts else "vide"


# -- application --------------------------------------------------------------------------


def apply_bundle(
    project: Project,
    bundle: dict[str, Any],
    *,
    title_ids: list[str] | None = None,
    clip_ids: list[str] | None = None,
) -> dict[str, int]:
    """Applique le style au projet en place (le contrôleur se charge du Ctrl+Z).

    Sous-titres : la piste. Titres : ``title_ids`` ou tous. Effets : remplacés sur
    ``clip_ids`` ou sur tous les clips vidéo. Voix : ``clip_ids`` ou tous les
    clips avec du son. Renvoie ce qui a été touché."""

    from cuvio.core.clip_effects import ClipEffect
    from cuvio.core.models.subtitle import SubtitleTrackSettings

    touched = {"subtitles": 0, "titles": 0, "effects": 0, "voice": 0}
    subtitles = bundle.get("subtitles")
    if isinstance(subtitles, dict) and subtitles:
        current = project.subtitle_track.to_dict()
        merged = {**current, **{k: deepcopy(v) for k, v in subtitles.items() if k != "style"}}
        if isinstance(subtitles.get("style"), dict):
            merged["style"] = {**current.get("style", {}), **subtitles["style"]}
        for key in ("visible", "locked", "burn_in"):
            merged[key] = current.get(key, merged.get(key))
        project.subtitle_track = SubtitleTrackSettings.from_dict(merged)
        touched["subtitles"] = 1
    style = bundle.get("title_style")
    if isinstance(style, dict) and style:
        wanted = set(title_ids) if title_ids else None
        for title in project.timeline.title_clips:
            if wanted is not None and title.id not in wanted:
                continue
            title.style = TitleStyle.from_dict(deepcopy(style))
            touched["titles"] += 1
    effects = bundle.get("effects")
    if isinstance(effects, list):
        wanted = set(clip_ids) if clip_ids else None
        for clip in project.timeline.clips:
            if wanted is not None and clip.id not in wanted:
                continue
            if wanted is None and not project.timeline.is_video_track(clip.track):
                continue
            new_effects = []
            for item in effects:
                source = ClipEffect.from_dict(deepcopy(item)) if isinstance(item, dict) else None
                if source is None:
                    continue
                # Nouvel identifiant : les images-clés d'intensité de l'ancien clip
                # ne sont pas transférées (elles dépendent de ses instants).
                effect = ClipEffect.create(source.kind)
                effect.amount = source.amount
                effect.enabled = source.enabled
                effect.params = dict(source.params)
                new_effects.append(effect)
            clip.effects = new_effects
            touched["effects"] += 1
    voice = bundle.get("voice")
    if isinstance(voice, dict) and voice:
        from cuvio.core.audio_enhancement import normalized_voice_settings

        values = normalized_voice_settings(voice)
        wanted = set(clip_ids) if clip_ids else None
        for clip in project.timeline.clips:
            if wanted is not None and clip.id not in wanted:
                continue
            media = project.media.get(clip.media_id)
            if wanted is None and (media is None or not media.has_audio):
                continue
            clip.voice_enhancement_enabled = True
            clip.voice_settings = dict(values)
            touched["voice"] += 1
    return touched


# -- stockage --------------------------------------------------------------------------------


def load_bundles() -> list[dict[str, Any]]:
    path = bundles_path()
    with _LOCK:
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return []
    items = data.get("styles", []) if isinstance(data, dict) else []
    bundles = [item for item in items if isinstance(item, dict) and str(item.get("name", "")).strip()]
    return bundles[:MAX_BUNDLES]


def _save(bundles: list[dict[str, Any]]) -> None:
    path = bundles_path()
    with _LOCK:
        path.parent.mkdir(parents=True, exist_ok=True)
        temporary = path.with_suffix(".tmp")
        temporary.write_text(
            json.dumps({"version": 1, "styles": bundles}, ensure_ascii=False, indent=2),
            encoding="utf-8",
        )
        os.replace(temporary, path)


def save_bundle(bundle: dict[str, Any]) -> list[dict[str, Any]]:
    """Ajoute ou remplace (même nom) ; renvoie la liste à jour."""

    name = str(bundle.get("name", "")).strip()
    if not name:
        raise ValueError("Donne un nom au style.")
    bundles = [item for item in load_bundles() if item.get("name", "").casefold() != name.casefold()]
    bundles.insert(0, bundle)
    bundles = bundles[:MAX_BUNDLES]
    _save(bundles)
    return bundles


def delete_bundle(name: str) -> list[dict[str, Any]]:
    bundles = [item for item in load_bundles() if item.get("name", "").casefold() != str(name).casefold()]
    _save(bundles)
    return bundles


def bundle(name: str) -> dict[str, Any] | None:
    return next((item for item in load_bundles()
                 if item.get("name", "").casefold() == str(name).casefold()), None)


__all__ = [
    "apply_bundle", "bundle", "bundle_summary", "bundles_path", "capture_bundle",
    "delete_bundle", "load_bundles", "save_bundle",
]
