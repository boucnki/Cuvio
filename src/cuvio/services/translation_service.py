"""Traduction hors ligne des sous-titres (V0.13.0).

Moteur : ``fxtranslate`` (licence MPL-2.0), qui fait tourner les modèles de
Firefox Translations (Mozilla, MPL-2.0) sur le processeur. Chaque paire de
langues pèse 20 à 40 Mo ; elle est téléchargée une seule fois puis tout se
fait sans connexion. Une paire sans modèle direct passe par l'anglais
(français → espagnol = français → anglais → espagnol).

La traduction garde les temps : elle se fait phrase par phrase (plusieurs
sous-titres d'une même phrase sont traduits ensemble puis le texte traduit
est réparti sur leurs temps d'origine), ou sous-titre par sous-titre. Les
mots traduits reçoivent des temps répartis dans leur sous-titre, pour que
les effets mot à mot fonctionnent.
"""

from __future__ import annotations

import os
import re
import threading
from collections.abc import Callable
from pathlib import Path

from cuvio.core.exceptions import CuvioError
from cuvio.core.models import SubtitleCue, SubtitleWord
from cuvio.services.diagnostic_service import diagnostic_log

TranslateFunction = Callable[[str], str]
Progress = Callable[[int, str], None]

PHRASES, CUES = "phrases", "cues"
# Fin de phrase : ponctuation finale (latine, CJK, arabe) ou silence.
_SENTENCE_END = re.compile(r"[.!?…。！？؟]['\"»”)\]]*$")
SENTENCE_GAP_US = 1_000_000
MAX_CUES_PER_SENTENCE = 6
# Langues écrites sans espaces : le texte se répartit caractère par caractère.
NO_SPACE_LANGUAGES = frozenset({"ja", "zh"})
# Codes de Firefox Translations quand ils diffèrent du code ISO court.
_ENGINE_CODES = {"zh": ("zh", "zh-Hans"), "pt": ("pt", "pt-BR", "pt-PT")}


class TranslationError(CuvioError):
    """Traduction impossible (modèle introuvable, pas de connexion…)."""


def default_translation_directory() -> Path:
    root = Path(os.environ.get("LOCALAPPDATA") or (Path.home() / ".local" / "share"))
    return root / "Cuvio" / "models" / "traduction"


# ---------------------------------------------------------------- répartition
def _flat(text: str) -> str:
    return " ".join(str(text).split())


def _units(text: str, language: str) -> list[str]:
    if language in NO_SPACE_LANGUAGES:
        return [char for char in text if not char.isspace()]
    return text.split()


def _join(units: list[str], language: str) -> str:
    return ("" if language in NO_SPACE_LANGUAGES else " ").join(units)


def sentence_groups(cues: list[SubtitleCue]) -> list[list[SubtitleCue]]:
    """Sous-titres consécutifs d'une même phrase."""

    groups: list[list[SubtitleCue]] = []
    current: list[SubtitleCue] = []
    for index, cue in enumerate(cues):
        current.append(cue)
        following = cues[index + 1] if index + 1 < len(cues) else None
        ends = bool(_SENTENCE_END.search(_flat(cue.text)))
        gap = following is None or following.start_us - cue.end_us > SENTENCE_GAP_US
        if ends or gap or len(current) >= MAX_CUES_PER_SENTENCE:
            groups.append(current)
            current = []
    if current:
        groups.append(current)
    return groups


def distribute(translated: str, group: list[SubtitleCue], language: str) -> list[str]:
    """Répartit le texte traduit sur les sous-titres du groupe, au prorata de
    la longueur de leur texte d'origine, en coupant de préférence après une
    ponctuation. Moins de mots que de sous-titres : pièces vides à la fin."""

    units = _units(_flat(translated), language)
    count = len(group)
    if count == 1 or not units:
        return [_join(units, language)] + [""] * (count - 1)
    if len(units) < count:
        return units + [""] * (count - len(units))
    weights = [max(1, len(_flat(cue.text))) for cue in group]
    total_weight = float(sum(weights))
    lengths = [len(unit) + (0 if language in NO_SPACE_LANGUAGES else 1) for unit in units]
    total = float(sum(lengths))
    cumulative, running = [], 0.0
    for length in lengths:
        running += length
        cumulative.append(running)
    cuts, previous, share = [], 0, 0.0
    for k in range(1, count):
        share += weights[k - 1]
        ideal = share / total_weight * total
        lowest, highest = previous + 1, len(units) - (count - k)
        best, best_score = lowest, float("inf")
        for cut in range(lowest, highest + 1):   # coupe après units[cut - 1]
            score = abs(cumulative[cut - 1] - ideal) / total
            if re.search(r"[,.;:!?…，。、！？]$", units[cut - 1]):
                score -= 0.08
            if score < best_score:
                best, best_score = cut, score
        cuts.append(best)
        previous = best
    bounds = [0, *cuts, len(units)]
    return [_join(units[a:b], language) for a, b in zip(bounds, bounds[1:])]


def spread_words(text: str, start_us: int, end_us: int, language: str) -> list[SubtitleWord]:
    """Temps des mots traduits : la durée du sous-titre partagée au prorata
    de la longueur de chaque mot."""

    units = _units(_flat(text), language) if language not in NO_SPACE_LANGUAGES \
        else [_flat(text)] if text.strip() else []
    if not units:
        return []
    weights = [len(unit) + 2 for unit in units]
    total = float(sum(weights))
    duration = max(1_000 * len(units), int(end_us) - int(start_us))
    words, cursor = [], float(start_us)
    for unit, weight in zip(units, weights):
        span = duration * weight / total
        words.append(SubtitleWord(unit, round(cursor), round(cursor + span)))
        cursor += span
    return words


def translate_cues(
    cues: list[SubtitleCue],
    translate: TranslateFunction,
    *,
    target_language: str,
    mode: str = PHRASES,
    max_lines: int = 2,
    progress: Progress | None = None,
    cancel_event: threading.Event | None = None,
) -> list[SubtitleCue]:
    """Nouveaux sous-titres traduits, aux mêmes temps (le texte d'origine
    n'est pas modifié)."""

    from cuvio.services.transcription_service import _caption_text

    ordered = sorted(cues, key=lambda cue: (cue.start_us, cue.end_us))
    groups = sentence_groups(ordered) if mode == PHRASES else [[cue] for cue in ordered]
    joiner = "" if target_language in NO_SPACE_LANGUAGES else " "
    result: list[SubtitleCue] = []
    for number, group in enumerate(groups):
        if cancel_event is not None and cancel_event.is_set():
            raise TranslationError("Traduction annulée.")
        source = " ".join(_flat(cue.text) for cue in group).strip()
        translated = translate(source).strip() if source else ""
        pieces = distribute(translated, group, target_language)
        carry: SubtitleCue | None = None
        for cue, piece in zip(group, pieces):
            if not piece:
                # Moins de mots que de sous-titres : le précédent s'allonge.
                if carry is not None:
                    carry.end_us = cue.end_us
                continue
            text = _caption_text(piece, max_lines) if joiner else piece
            carry = SubtitleCue(start_us=cue.start_us, end_us=cue.end_us, text=text,
                                look=dict(cue.look), speaker=cue.speaker)
            result.append(carry)
        if progress is not None:
            progress(round((number + 1) * 100 / max(1, len(groups))),
                     f"Traduction… {number + 1}/{len(groups)}")
    for cue in result:   # temps des mots, après les allongements éventuels
        cue.words = spread_words(cue.text.replace("\n", " "), cue.start_us, cue.end_us,
                                 target_language)
    return result


# --------------------------------------------------------------------- moteur
class TranslationService:
    """Modèles Firefox Translations via ``fxtranslate``, gardés en mémoire."""

    def __init__(self, directory: Path | None = None) -> None:
        self.directory = directory or default_translation_directory()
        self._engines: dict[tuple[str, str], object] = {}
        self._lock = threading.Lock()

    @staticmethod
    def available() -> bool:
        try:
            import fxtranslate  # noqa: F401
        except Exception:  # noqa: BLE001
            return False
        return True

    def _load(self, source: str, target: str):
        from fxtranslate import Translator

        self.directory.mkdir(parents=True, exist_ok=True)
        errors = []
        for src in _ENGINE_CODES.get(source, (source,)):
            for trg in _ENGINE_CODES.get(target, (target,)):
                try:
                    return Translator.load(src, trg, cache_dir=str(self.directory))
                except ValueError as exc:
                    errors.append(str(exc))
        raise TranslationError("; ".join(errors[-2:]) or f"{source} → {target}")

    def translator(self, source: str, target: str) -> TranslateFunction:
        """Fonction texte → texte ; télécharge le modèle au premier usage."""

        source, target = source.lower(), target.lower()
        if source == target:
            return lambda text: text
        if not self.available():
            raise TranslationError(
                "Le moteur de traduction n'est pas installé. Relancez INSTALLER_CUVIO.")
        with self._lock:
            key = (source, target)
            if key not in self._engines:
                try:
                    self._engines[key] = self._load(source, target)
                except TranslationError:
                    if "en" in key:
                        raise
                    # Pas de modèle direct : on passe par l'anglais.
                    first = self.translator_engine(source, "en")
                    second = self.translator_engine("en", target)
                    self._engines[key] = _Pivot(first, second)
            engine = self._engines[key]
        return engine.translate_long

    def translator_engine(self, source: str, target: str):
        key = (source, target)
        if key not in self._engines:
            self._engines[key] = self._load(source, target)
        return self._engines[key]

    def translate_cues(self, cues, source: str, target: str, *, mode: str = PHRASES,
                       max_lines: int = 2, progress: Progress | None = None,
                       cancel_event: threading.Event | None = None) -> list[SubtitleCue]:
        if progress:
            progress(0, "Préparation du modèle de traduction (téléchargé une seule fois)…")
        try:
            translate = self.translator(source, target)
        except TranslationError as exc:
            diagnostic_log("translation_model_error", level="ERROR", source=source,
                           target=target, error=str(exc)[-400:])
            raise TranslationError(
                f"Modèle de traduction indisponible ({source} → {target}). "
                "Vérifiez la connexion pour le premier téléchargement.\n\n" + str(exc)
            ) from exc
        result = translate_cues(cues, translate, target_language=target, mode=mode,
                                max_lines=max_lines, progress=progress,
                                cancel_event=cancel_event)
        diagnostic_log("translation_done", source=source, target=target, mode=mode,
                       cues=len(cues), translated=len(result))
        return result


class _Pivot:
    def __init__(self, first, second) -> None:
        self.first, self.second = first, second

    def translate_long(self, text: str) -> str:
        return self.second.translate_long(self.first.translate_long(text))


_SHARED: TranslationService | None = None


def shared_translation_service() -> TranslationService:
    global _SHARED
    if _SHARED is None:
        _SHARED = TranslationService()
    return _SHARED


__all__ = [
    "CUES",
    "PHRASES",
    "TranslationError",
    "TranslationService",
    "default_translation_directory",
    "distribute",
    "sentence_groups",
    "shared_translation_service",
    "spread_words",
    "translate_cues",
]
