"""Langues des sous-titres (V0.13.0).

Le projet affiche une piste ACTIVE (``Project.subtitles`` / ``subtitle_track``,
lue par tout le logiciel : lecteur, export, timeline) ; les autres langues
attendent dans ``Project.subtitle_languages``. Changer de langue échange
simplement les contenus.
"""

from __future__ import annotations

from copy import deepcopy

from cuvio.core.models import Project, SubtitleLanguageTrack, normalized_subtitles

# (code ISO 639-1, nom en français, nom dans la langue). Les sept premières sont
# les langues principales de la feuille de route.
LANGUAGES: tuple[tuple[str, str, str], ...] = (
    ("fr", "Français", "Français"),
    ("en", "Anglais", "English"),
    ("es", "Espagnol", "Español"),
    ("pt", "Portugais", "Português"),
    ("de", "Allemand", "Deutsch"),
    ("it", "Italien", "Italiano"),
    ("nl", "Néerlandais", "Nederlands"),
    ("ar", "Arabe", "العربية"),
    ("tr", "Turc", "Türkçe"),
    ("ru", "Russe", "Русский"),
    ("uk", "Ukrainien", "Українська"),
    ("pl", "Polonais", "Polski"),
    ("ja", "Japonais", "日本語"),
    ("zh", "Chinois", "中文"),
    ("ko", "Coréen", "한국어"),
    ("hi", "Hindi", "हिन्दी"),
    ("sv", "Suédois", "Svenska"),
    ("da", "Danois", "Dansk"),
    ("fi", "Finnois", "Suomi"),
    ("el", "Grec", "Ελληνικά"),
    ("cs", "Tchèque", "Čeština"),
    ("ro", "Roumain", "Română"),
    ("hu", "Hongrois", "Magyar"),
    ("ca", "Catalan", "Català"),
    ("id", "Indonésien", "Bahasa Indonesia"),
    ("vi", "Vietnamien", "Tiếng Việt"),
)
MAIN_LANGUAGES = ("fr", "en", "es", "pt", "de", "it", "nl")
RIGHT_TO_LEFT = frozenset({"ar", "he", "fa", "ur"})
_NAMES = {code: name for code, name, _native in LANGUAGES}


def language_name(code: str) -> str:
    code = str(code or "").strip().lower()
    if not code:
        return "Langue inconnue"
    return _NAMES.get(code, code.upper())


def track_label(code: str, translated_from: str = "") -> str:
    """« Anglais (traduit du français) » ou « Français »."""

    name = language_name(code)
    if translated_from:
        return f"{name} (traduit : {language_name(translated_from).lower()})"
    return name


def project_languages(project: Project) -> list[str]:
    """Langue active d'abord, puis les autres pistes."""

    codes = [project.subtitle_language] if (project.subtitle_language or project.subtitles) else []
    codes += [track.language for track in project.subtitle_languages
              if track.language not in codes]
    return codes


def find_track(project: Project, code: str) -> SubtitleLanguageTrack | None:
    code = str(code or "").strip().lower()
    return next((t for t in project.subtitle_languages if t.language == code), None)


def _active_as_track(project: Project) -> SubtitleLanguageTrack:
    return SubtitleLanguageTrack(
        language=project.subtitle_language,
        cues=deepcopy(project.subtitles),
        track=deepcopy(project.subtitle_track),
        translated_from=project.subtitle_translated_from,
    )


def switch_language(project: Project, code: str) -> bool:
    """Rend la piste ``code`` active ; la piste active part dans les autres."""

    code = str(code or "").strip().lower()
    if code == project.subtitle_language:
        return False
    target = find_track(project, code)
    if target is None:
        return False
    others = [t for t in project.subtitle_languages if t is not target]
    if project.subtitles or project.subtitle_language:
        others.insert(0, _active_as_track(project))
    project.subtitle_languages = others
    project.subtitles = normalized_subtitles(deepcopy(target.cues))
    project.subtitle_track = deepcopy(target.track)
    project.subtitle_language = target.language
    project.subtitle_translated_from = target.translated_from
    return True


def store_language(project: Project, code: str, cues, track, *,
                   translated_from: str = "", activate: bool = False) -> None:
    """Ajoute ou remplace la piste ``code`` (active ou en attente)."""

    code = str(code or "").strip().lower()
    if code == project.subtitle_language:
        project.subtitles = normalized_subtitles(list(cues))
        project.subtitle_track = track
        project.subtitle_translated_from = translated_from
        return
    project.subtitle_languages = [t for t in project.subtitle_languages if t.language != code]
    project.subtitle_languages.append(SubtitleLanguageTrack(
        language=code, cues=list(cues), track=track, translated_from=translated_from))
    if activate:
        switch_language(project, code)


def remove_language(project: Project, code: str) -> bool:
    """Supprime une piste. La piste active n'est supprimée que s'il en reste une autre."""

    code = str(code or "").strip().lower()
    if code == project.subtitle_language:
        if not project.subtitle_languages:
            return False
        switch_language(project, project.subtitle_languages[0].language)
    before = len(project.subtitle_languages)
    project.subtitle_languages = [t for t in project.subtitle_languages if t.language != code]
    return len(project.subtitle_languages) != before


def project_with_language(project: Project, code: str) -> Project:
    """Copie du projet avec la langue ``code`` active (export par langue)."""

    copy = Project.from_dict(project.to_dict(include_sequences=False))
    switch_language(copy, code)
    return copy


__all__ = [
    "LANGUAGES",
    "MAIN_LANGUAGES",
    "RIGHT_TO_LEFT",
    "find_track",
    "language_name",
    "project_languages",
    "project_with_language",
    "remove_language",
    "store_language",
    "switch_language",
    "track_label",
]
