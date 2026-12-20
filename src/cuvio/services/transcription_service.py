from __future__ import annotations

import os
import re
import tempfile
import threading
import textwrap
import time
from collections.abc import Callable, Iterable
from pathlib import Path
from types import SimpleNamespace
from typing import Any

from cuvio.core.exceptions import CuvioError, ExportError
from cuvio.core.models import Project, SubtitleCue, SubtitleWord, normalized_subtitles
from cuvio.engines.export_engine import ExportEngine
from cuvio.services.diagnostic_service import diagnostic_log


TranscriptionProgress = Callable[[int, str], None]

FRENCH_HIGH_ACCURACY_MODEL = "large-v3"
FAST_MODEL = "large-v3-turbo"
FRENCH_BEAM_SIZE = 5

# « fast » : large-v3-turbo = same encoder as large-v3 but 4 decoder layers
# instead of 32.  Decoding (the slow part on CPU) is several times faster for
# a French accuracy very close to large-v3.  « precise » keeps large-v3.
TRANSCRIPTION_PROFILES: dict[str, dict[str, Any]] = {
    "fast": {"model": FAST_MODEL, "beam_size": 5, "patience": 1.0},
    "precise": {"model": FRENCH_HIGH_ACCURACY_MODEL, "beam_size": 5, "patience": 1.0},
}
DEFAULT_TRANSCRIPTION_PROFILE = "fast"
FRENCH_PUNCTUATION_HINT = (
    "Bonjour à tous ! Aujourd'hui, je vous explique tout, d'accord ? "
    "C'est parti."
)
# V1.10.0 : indice de ponctuation SANS sa dernière phrase (« C'est parti. »,
# « Let's go. »…) : Whisper la collait sur ce qu'il entendait mal (« Chewie, c'est
# parti ! » chez Clément). Le reste donne la ponctuation ; une phrase de l'indice
# recopiée telle quelle est retirée (voir copies_hint).
def soft_punctuation_hint(language: str | None) -> str:
    hint = PUNCTUATION_HINTS.get(str(language or ""), "")
    parts = re.findall(r"[^.!?¡¿]*[.!?]+", hint)
    return "".join(parts[:-1]).strip() if len(parts) > 1 else hint


def _plain(text: str) -> str:
    text = str(text).lower().replace("’", "'")
    return " ".join(re.sub(r"[^\w' ]+", " ", text).split())


def copies_hint(segment: Any, hint: str) -> bool:
    """Phrase entière de l'indice recopiée par Whisper (pas des mots du locuteur)."""

    if not hint:
        return False
    text = _plain(getattr(segment, "text", ""))
    if not text:
        return False
    sentences = {_plain(part) for part in re.findall(r"[^.!?¡¿]*[.!?]+", hint)} | {_plain(hint)}
    return text in sentences


# V0.13.0 : même indice de ponctuation pour les autres langues principales
# (Whisper imite le style ponctué de l'indice, répété à chaque fenêtre).
PUNCTUATION_HINTS: dict[str, str] = {
    "fr": FRENCH_PUNCTUATION_HINT,
    "en": "Hello everyone! Today, I'll explain everything, okay? Let's go.",
    "es": "¡Hola a todos! Hoy os lo explico todo, ¿vale? ¡Vamos allá!",
    "pt": "Olá a todos! Hoje vou explicar tudo, tá bom? Vamos lá.",
    "de": "Hallo zusammen! Heute erkläre ich euch alles, okay? Los geht's.",
    "it": "Ciao a tutti! Oggi vi spiego tutto, va bene? Andiamo.",
    "nl": "Hallo allemaal! Vandaag leg ik alles uit, oké? We gaan beginnen.",
}
# V0.13.1 : « garder les hésitations » — Whisper, entraîné sur des textes
# propres, efface les « euh » ; un indice qui en contient l'incite à les
# écrire (pour pouvoir les couper ensuite au montage par le texte).
FILLER_HINTS: dict[str, str] = {
    "fr": "Euh, alors, hum, je pense que, euh, c'est ça.",
    "en": "Um, so, uh, I think, hmm, you know.",
    "es": "Eh, bueno, este, mmm, pues, eh.",
    "pt": "É, então, hum, tipo, ahn.",
    "de": "Äh, also, ähm, ich glaube, hm.",
    "it": "Ehm, allora, cioè, eh, mmm.",
    "nl": "Eh, nou, ehm, ik denk, hm.",
}
# V0.13.4 : détection de la parole plus sensible (voix loin du micro, sous
# la musique) ; le seuil de faster-whisper est 0,5.
VAD_PARAMETERS: dict[str, Any] = {
    "threshold": 0.35,
    "min_silence_duration_ms": 250,
    "speech_pad_ms": 400,
}
# V0.18.8 : mode « sensible » demandé par Claude (make_subtitles sensitive=true) :
# voix couverte par un film ou très loin du micro. Lu à chaque transcription.
SENSITIVE_VAD_PARAMETERS: dict[str, Any] = {
    "threshold": 0.18,
    "min_silence_duration_ms": 400,
    "speech_pad_ms": 600,
}
SENSITIVE_MODE = False
# Phrases que Whisper invente sur un silence ou de la musique (il les a vues
# à la fin de milliers de vidéos sous-titrées).
_HALLUCINATIONS = (
    "sous-titres réalisés par la communauté d'amara.org",
    "sous-titres réalisés para la communauté d'amara.org",
    "sous-titrage société radio-canada",
    "sous-titrage st' 501",
    "sous-titrage st'501",
    "sous-titres par la communauté d'amara.org",
    "subtitles by the amara.org community",
    "merci d'avoir regardé cette vidéo",
    "merci d'avoir regardé",
    "abonnez-vous",
)


_CREDIT_LINE = re.compile(
    r"^(sous-?titr(es|age)( fran[cç]ais)?( r[ée]alis[ée]e?s?)? (par|de)\b"
    r"|subtitles? (by|from)\b|captions? by\b|transcri(bed|ption) by\b"
    r"|untertitel (von|im auftrag)\b|subt[ií]tulos (por|realizados por)\b"
    r"|sottotitoli (a cura di|creati da)\b)")


def is_hallucination(segment: Any) -> bool:
    """Phrase inventée sur un silence (V0.13.4)."""

    raw = str(getattr(segment, "text", ""))
    # V1.10.0 : Whisper parti en boucle (« ............... » à la place de 13 s de
    # parole chez Clément) : la phrase est retirée, le passage est relu.
    if re.search(r"([.!?,…])\1{4,}", raw) or re.search(r"(?:[.…]\s*){8,}", raw):
        return True
    duration = float(getattr(segment, "end", 0.0) or 0.0) - float(getattr(segment, "start", 0.0) or 0.0)
    if duration > 2.0 and not re.search(r"\w", raw):
        return True  # plusieurs secondes « transcrites » sans un seul mot
    text = " ".join(raw.lower().replace("’", "'").split())
    text = text.strip(" .!?…,")
    if not text:
        return False
    if re.search(r"\b(\w+)(\W+\1\b){4,}", text):
        return True
    if "amara.org" in text or "radio-canada" in text or text.startswith("sous-titrage st"):
        return True
    # V1.10.0 : « Sous-titrage FR ? », « Sous-titrage : … » inventés sur une musique
    # (vidéo test.mp4 de Clément) : la phrase entière n'est qu'un générique.
    if re.match(r"^sous-?titrage\b[\s:.,!?-]*(fr|fran[cç]ais|vf|vostfr)?[\s:.,!?-]*$", text):
        return True
    # V1.3.0 : générique inventé sur une musique (« Sous-titres par Jérémy Diaz »
    # chez Clément) : personne ne prononce ces mots dans une vidéo.
    if _CREDIT_LINE.match(text):
        return True
    if text in _HALLUCINATIONS:
        no_speech = float(getattr(segment, "no_speech_prob", 0.0) or 0.0)
        logprob = float(getattr(segment, "avg_logprob", 0.0) or 0.0)
        return no_speech > 0.3 or logprob < -0.8
    return False


# ------------------------------------------------- relecture automatique (V0.13.6)
# Whisper écrit souvent les majuscules françaises sans accent (« A l'inverse »,
# « Ecoute », « Etre », « Ca ») : les mots courants sont corrigés.
_FRENCH_CAPITALS = {
    "a": "À", "ca": "Ça", "etre": "Être", "etat": "État", "etats": "États",
    "ete": "Été", "ecole": "École", "ecoles": "Écoles", "ecoute": "Écoute",
    "ecoutez": "Écoutez", "evidemment": "Évidemment", "egalement": "Également",
    "enorme": "Énorme", "enormement": "Énormément", "eleve": "Élève",
    "eleves": "Élèves", "economie": "Économie", "energie": "Énergie",
    "epoque": "Époque", "equipe": "Équipe", "etape": "Étape", "etapes": "Étapes",
    "etudiant": "Étudiant", "etudiante": "Étudiante", "etudiants": "Étudiants",
    "evenement": "Événement", "evenements": "Événements", "evolution": "Évolution",
    "ecran": "Écran", "ecrire": "Écrire", "ecrit": "Écrit", "element": "Élément",
    "elements": "Éléments", "emotion": "Émotion", "emotions": "Émotions",
    "episode": "Épisode", "etait": "Était", "etaient": "Étaient", "etions": "Étions",
    "etes": "Êtes", "evidement": "Évidemment", "elle-meme": "Elle-même",
    "ecouter": "Écouter", "eviter": "Éviter", "enfin": "Enfin",
}


def _french_word(token: str, sentence_start: bool) -> str:
    match = re.match(r"^([A-Za-z\-]+)(.*)$", token)
    if not match:
        return token
    word, tail = match.groups()
    if not word[:1].isupper():
        return token
    fixed = _FRENCH_CAPITALS.get(word.casefold())
    if fixed is None:
        return token
    if word.casefold() == "a" and not sentence_start:
        return token            # « Il a » au milieu d'une phrase : verbe
    if word.isupper() and len(word) > 1:
        fixed = fixed.upper()
    return fixed + tail


def polish_segments(segments: list[Any], language: str) -> list[Any]:
    """Relecture sans modèle (V0.13.6) : majuscules accentuées en français,
    répétitions en boucle (la même phrase trois fois de suite) retirées."""

    result: list[Any] = []
    repeats = 0
    previous_text = None
    for segment in segments:
        text = " ".join(str(getattr(segment, "text", "")).split()).casefold()
        if text and text == previous_text:
            repeats += 1
            if repeats >= 2:
                diagnostic_log("transcription_repeat_dropped", text=text[:80])
                continue
        else:
            repeats = 0
        previous_text = text
        if (language or "").startswith("fr"):
            segment = _polish_french(segment)
        result.append(segment)
    return result


def _polish_french(segment: Any) -> Any:
    words = list(getattr(segment, "words", None) or [])
    changed = False
    new_words = []
    sentence_start = True
    for word in words:
        token = str(getattr(word, "word", ""))
        stripped = token.strip()
        fixed = _french_word(stripped, sentence_start) if stripped else stripped
        if fixed != stripped:
            changed = True
            token = token.replace(stripped, fixed, 1)
            word = SimpleNamespace(word=token, start=getattr(word, "start", 0.0),
                                   end=getattr(word, "end", 0.0),
                                   probability=getattr(word, "probability", None))
        new_words.append(word)
        if stripped:
            sentence_start = stripped.endswith((".", "!", "?", "…"))
    text = str(getattr(segment, "text", ""))
    parts = re.split(r"(\s+)", text)
    sentence_start = True
    for index, part in enumerate(parts):
        if not part or part.isspace():
            continue
        fixed = _french_word(part, sentence_start)
        if fixed != part:
            parts[index] = fixed
            changed = True
        sentence_start = part.endswith((".", "!", "?", "…"))
    if not changed:
        return segment
    return SimpleNamespace(
        start=getattr(segment, "start", 0.0), end=getattr(segment, "end", 0.0),
        text="".join(parts), words=new_words,
        avg_logprob=getattr(segment, "avg_logprob", None),
        no_speech_prob=getattr(segment, "no_speech_prob", None),
        compression_ratio=getattr(segment, "compression_ratio", None),
    )


def vocabulary_hint(text: str) -> str:
    """« Loulou, Kingdom Hearts » → « Loulou, Kingdom Hearts. » (V0.13.4)."""

    words = [" ".join(part.split()) for part in str(text or "").replace(";", ",").replace("\n", ",").split(",")]
    words = [word for word in words if word][:40]
    return (", ".join(words) + ".") if words else ""


# Détection automatique : en dessous de cette probabilité, la langue est
# quand même gardée mais signalée comme incertaine dans le diagnostic.
LANGUAGE_CONFIDENCE = 0.5
# Above this length the batched pipeline decodes several speech chunks at once.
BATCHED_MIN_DURATION_US = 90_000_000
# On an NVIDIA GPU the batched pipeline pays off much earlier (V0.4.9.2:
# 68 s took 33 s sequentially on a GTX 1650, i.e. 2× realtime).
BATCHED_MIN_DURATION_GPU_US = 20_000_000
GPU_BATCH_SIZE = 8

_MODEL_LOCK = threading.Lock()
_LOADED_MODEL: dict[str, Any] = {}
# Set once a GPU run failed (typically missing cuBLAS/cuDNN DLLs on Windows).
_CUDA_DISABLED = False


# CUDA 12 libraries installed once by INSTALLER_CUVIO (pip --target), kept
# outside the Python environment so that every later Cuvio version reuses
# them without downloading ~1 GB again.
# (package, files that must exist, files pre-loaded by absolute path).
# cuDNN is not pre-loaded: CTranslate2 ships its own cudnn64_9.dll entry
# point (same version, installer pins it) which finds the sub-libraries here.
_CUDA_LIBRARIES = (
    ("cublas", ("cublasLt64_12.dll", "cublas64_12.dll"), ("cublasLt64_12.dll", "cublas64_12.dll")),
    ("cudnn", ("cudnn64_9.dll", "cudnn_ops64_9.dll", "cudnn_cnn64_9.dll"), ()),
)
_DLL_DIRECTORY_HANDLES: list[Any] = []
_CUDA_STATUS: dict[str, Any] = {}
_CUDA_PREPARE_LOCK = threading.Lock()


def runtime_root() -> Path:
    local_data = os.environ.get("LOCALAPPDATA")
    root = Path(local_data) if local_data else Path.home() / ".cuvio"
    current = root / "Cuvio" / "Runtime"
    # Moteur Python partagé installé du temps de CutDeck : il ne se déplace pas.
    legacy = root / "CutDeck" / "Runtime"
    if not current.exists() and legacy.is_dir():
        return legacy
    return current


def gpu_library_directory() -> Path:
    return runtime_root() / "GpuCuda12"


def _cuda_search_roots() -> list[Path]:
    roots = [gpu_library_directory() / "nvidia"]
    try:  # nvidia-* wheels installed directly in the Python environment
        import nvidia  # type: ignore[import-not-found]

        roots.extend(Path(path) for path in getattr(nvidia, "__path__", []))
    except Exception:  # noqa: BLE001
        pass
    return roots


def prepare_cuda_runtime() -> dict[str, Any]:
    """Make cuBLAS 12 / cuDNN 9 loadable BEFORE CTranslate2 is imported.

    V0.4.8.3 diagnostic: the GPU was detected but decoding failed with
    « cublas64_12.dll is not found ».  The DLL folders are added to the
    search path and the libraries are pre-loaded by absolute path, so the
    versions installed by Cuvio are the ones CTranslate2 uses.
    Returns a status dict (also written to the diagnostic).
    """

    with _CUDA_PREPARE_LOCK:
        if _CUDA_STATUS:
            return dict(_CUDA_STATUS)
        status: dict[str, Any] = {"platform": os.name, "libraries": {}}
        if os.name != "nt":
            status["ready"] = True  # Linux wheels resolve CUDA themselves
            _CUDA_STATUS.update(status)
            return dict(status)
        import ctypes

        found_all = True
        for package, dll_names, preload in _CUDA_LIBRARIES:
            located = None
            for root in _cuda_search_roots():
                candidate = root / package / "bin"
                if all((candidate / name).is_file() for name in dll_names):
                    located = candidate
                    break
            if located is None:
                status["libraries"][package] = "absent"
                found_all = False
                continue
            try:
                _DLL_DIRECTORY_HANDLES.append(os.add_dll_directory(str(located)))
            except (OSError, AttributeError):
                pass
            os.environ["PATH"] = str(located) + os.pathsep + os.environ.get("PATH", "")
            try:
                for name in preload:
                    ctypes.WinDLL(str(located / name))
                status["libraries"][package] = str(located)
            except OSError as exc:
                status["libraries"][package] = f"erreur: {exc}"
                found_all = False
        status["ready"] = found_all
        if not found_all:
            status["reason"] = (
                "Bibliothèques CUDA 12 absentes : relancez INSTALLER_CUVIO.bat "
                "(installées une seule fois, gardées pour les versions suivantes)."
            )
        _CUDA_STATUS.update(status)
        return dict(status)


def _gpu_name() -> str:
    try:
        import subprocess

        output = subprocess.run(
            ["nvidia-smi", "--query-gpu=name,driver_version", "--format=csv,noheader"],
            capture_output=True,
            text=True,
            timeout=4,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        return output.stdout.strip().splitlines()[0] if output.returncode == 0 else ""
    except Exception:  # noqa: BLE001
        return ""


def transcription_device() -> tuple[str, str]:
    """(device, compute_type): NVIDIA GPU when it can really run, else CPU."""

    if _CUDA_DISABLED or os.environ.get("CUVIO_TRANSCRIPTION_CPU") == "1":
        return "cpu", "int8"
    runtime = prepare_cuda_runtime()
    try:
        import ctranslate2

        count = int(ctranslate2.get_cuda_device_count())
    except Exception:  # noqa: BLE001 - no CUDA runtime is the normal case
        count = 0
    if count > 0 and not _CUDA_STATUS.get("logged"):
        _CUDA_STATUS["logged"] = True
        diagnostic_log(
            "transcription_gpu_check",
            gpu=_gpu_name(),
            cuda_devices=count,
            cuda_libraries=runtime.get("libraries"),
            ready=bool(runtime.get("ready")),
            reason=runtime.get("reason", ""),
        )
    if count > 0 and runtime.get("ready"):
        return "cuda", _gpu_compute_type()
    return "cpu", "int8"


def _gpu_compute_type() -> str:
    """int8_float16 when the GPU supports it (V0.4.9.11): about half the
    video memory of float16 and usually faster on a GTX 1650-class card.
    ``CUVIO_TRANSCRIPTION_FP16=1`` keeps float16."""

    if os.environ.get("CUVIO_TRANSCRIPTION_FP16") == "1":
        return "float16"
    try:
        import ctranslate2

        supported = set(ctranslate2.get_supported_compute_types("cuda"))
    except Exception:  # noqa: BLE001
        return "float16"
    return "int8_float16" if "int8_float16" in supported else "float16"


def model_is_downloaded(model_size: str, directory: Path) -> bool:
    from_repo = {
        FAST_MODEL: "mobiuslabsgmbh--faster-whisper-large-v3-turbo",
        FRENCH_HIGH_ACCURACY_MODEL: "Systran--faster-whisper-large-v3",
    }.get(model_size, "")
    if not from_repo:
        return False
    snapshots = directory / f"models--{from_repo}" / "snapshots"
    try:
        return any((path / "model.bin").is_file() for path in snapshots.iterdir())
    except OSError:
        return False


class TranscriptionError(CuvioError):
    pass


def default_model_directory() -> Path:
    local_data = os.environ.get("LOCALAPPDATA")
    root = Path(local_data) if local_data else Path.home() / ".cuvio"
    return root / "Cuvio" / "models" / "whisper"


def _normalize_transcript_text(text: str) -> str:
    """Repair spacing introduced by word-token timestamps, especially in French."""

    normalized = " ".join(str(text).strip().split())
    normalized = re.sub(r"\s*[’']\s*", "'", normalized)
    normalized = re.sub(r"(?<=\w)\s*-\s*(?=\w)", "-", normalized)
    normalized = re.sub(r"\s+([,.;:!?])", r"\1", normalized)
    normalized = re.sub(r"([¿¡])\s+", r"\1", normalized)
    # V0.13.0 : japonais et chinois s'écrivent sans espace entre les mots.
    normalized = _CJK_SPACE.sub("", normalized)
    return normalized.strip()


_CJK = "\u3000-\u303f\u3040-\u30ff\u3400-\u4dbf\u4e00-\u9fff\uff00-\uffef"
_CJK_SPACE = re.compile(f"(?<=[{_CJK}])\\s+(?=[{_CJK}])")


def _join_tokens(tokens: Iterable[str]) -> str:
    return _normalize_transcript_text(" ".join(tokens))


LINE_WIDTH_CHARS = 42
MAX_WORDS_PER_CUE = 12


def _caption_text(text: str, max_lines: int = 2) -> str:
    normalized = _normalize_transcript_text(text)
    max_lines = max(1, int(max_lines))
    if len(normalized) <= LINE_WIDTH_CHARS or max_lines == 1:
        return normalized
    balanced = _balanced_lines(normalized, max_lines)
    if balanced is not None:
        return balanced
    lines = textwrap.wrap(
        normalized,
        width=LINE_WIDTH_CHARS,
        break_long_words=False,
        break_on_hyphens=False,
    )
    if len(lines) <= max_lines:
        return "\n".join(lines)
    return "\n".join([*lines[: max_lines - 1], " ".join(lines[max_lines - 1:])])


def _line_cut_cost(words: list[str], index: int) -> float:
    """Coût d'un retour à la ligne avant ``words[index]`` (V0.13.6)."""

    before, after = words[index - 1], words[index]
    cost = 0.0
    if before.endswith((".", "!", "?", "…")):
        cost -= 10.0
    elif before.endswith((",", ";", ":")):
        cost -= 7.0
    cost += _weak_penalty(before, 14.0)
    if _bare(after) in _STRONG_STARTS:
        cost -= 3.0
    return cost


def _balanced_lines(text: str, max_lines: int) -> str | None:
    """Deux lignes équilibrées, coupées entre deux groupes de sens.

    Jamais « la santé | mentale » ni « faire face aux | difficultés » :
    on coupe de préférence après une ponctuation ou avant « et / qui /
    parce que », chaque ligne sous ``LINE_WIDTH_CHARS`` si possible.
    """

    words = text.split()
    if len(words) < 2 or max_lines < 2:
        return None
    total = len(text)
    best = None
    for index in range(1, len(words)):
        first = " ".join(words[:index])
        second = " ".join(words[index:])
        overflow = max(0, len(first) - LINE_WIDTH_CHARS) + max(0, len(second) - LINE_WIDTH_CHARS)
        cost = overflow * 4.0 + abs(len(first) - len(second)) * 0.35
        cost += _line_cut_cost(words, index)
        # Deux lignes : la première un peu plus courte se lit mieux.
        if len(first) > len(second) + 6:
            cost += 2.0
        if best is None or cost < best[0]:
            best = (cost, first, second)
    if best is None:
        return None
    _cost, first, second = best
    if max_lines >= 3 and len(second) > LINE_WIDTH_CHARS:
        rest = _balanced_lines(second, max_lines - 1)
        if rest is not None:
            return first + "\n" + rest
    return first + "\n" + second if total > LINE_WIDTH_CHARS else text


def _grouping(max_words: int, max_lines: int) -> tuple[int, int, int]:
    """(max_words or 0 = auto, max_lines, max characters per caption)."""

    words = max(0, min(MAX_WORDS_PER_CUE, int(max_words or 0)))
    lines = max(1, min(4, int(max_lines or 2)))
    # 1 line ≈ 42 characters ; 2 lines keep the historical 76.
    chars = LINE_WIDTH_CHARS if lines == 1 else min(76 + 38 * (lines - 2), 160)
    return words, lines, chars


def cues_from_whisper_segments(
    segments: Iterable[Any],
    *,
    duration_us: int,
    max_words: int = 0,
    max_lines: int = 2,
) -> list[SubtitleCue]:
    """Convert word timestamps to short, readable SRT captions.

    ``max_words`` (V0.4.8.3.1): 0 = automatic (phrase based, historical
    behaviour); 1..12 = never more words than that in one caption, cut
    preferably at punctuation.  ``max_lines`` limits the line wrapping.
    """

    max_words, max_lines, max_chars = _grouping(max_words, max_lines)
    cues: list[SubtitleCue] = []
    timeline_end = max(1_000, int(duration_us))

    def append(
        start_s: float,
        end_s: float,
        text: str,
        words: list[SubtitleWord] | None = None,
    ) -> None:
        clean = _caption_text(text, max_lines)
        if not clean:
            return
        start_us = max(0, min(round(float(start_s) * 1_000_000), timeline_end))
        end_us = max(start_us + 120_000, round(float(end_s) * 1_000_000))
        end_us = min(max(start_us + 1_000, end_us), timeline_end)
        if end_us > start_us:
            cues.append(
                SubtitleCue(
                    start_us=start_us, end_us=end_us, text=clean, words=list(words or [])
                )
            )

    segments = list(segments)
    if max_words and all(getattr(segment, "words", None) for segment in segments):
        _fixed_word_groups(segments, max_words, max_chars, append)
        return _reading_time(_without_overlaps(_spread_flash_cues(
            normalized_subtitles(cues), max_words, max_lines,
        )), automatic=False)
    if segments and all(getattr(segment, "words", None) for segment in segments):
        # V0.13.6 : mode automatique, découpage optimal par groupes de souffle.
        _auto_word_groups(segments, max_chars, append)
        return _reading_time(_without_overlaps(normalized_subtitles(cues)), automatic=True)

    for segment in segments:
        words = list(getattr(segment, "words", None) or [])
        if not words:
            append(
                float(getattr(segment, "start", 0.0)),
                float(getattr(segment, "end", 0.0)),
                str(getattr(segment, "text", "")),
            )
            continue

        group: list[str] = []
        group_words: list[SubtitleWord] = []
        group_start = float(getattr(words[0], "start", getattr(segment, "start", 0.0)))
        group_end = group_start
        previous_end = group_start

        def flush() -> None:
            nonlocal group, group_words, group_start, group_end
            if group:
                append(group_start, group_end, " ".join(group), group_words)
            group = []
            group_words = []

        for word in words:
            token = str(getattr(word, "word", "")).strip()
            if not token:
                continue
            word_start = float(getattr(word, "start", previous_end))
            word_end = float(getattr(word, "end", word_start + 0.12))
            candidate = _join_tokens([*group, token])
            # Apostrophe tails and lone punctuation (« ! », « ? ») stay glued
            # to the previous word and never count as a word.
            joins_previous_word = token.startswith(("'", "’")) or not any(
                char.isalnum() for char in token
            )
            should_break_before = bool(group) and not joins_previous_word and (
                len(candidate) > max_chars
                or word_end - group_start > 5.0
                or word_start - previous_end > 0.8
                or (max_words and _spoken_words(group) >= max_words)
            )
            if should_break_before:
                flush()
                group_start = word_start
            if not group:
                group_start = word_start
            group.append(token)
            probability = getattr(word, "probability", None)
            group_words.append(
                SubtitleWord(
                    text=token,
                    start_us=round(word_start * 1_000_000),
                    end_us=round(max(word_end, word_start + 0.001) * 1_000_000),
                    probability=None if probability is None else float(probability),
                )
            )
            group_end = word_end
            previous_end = word_end
            if max_words:
                # Fixed word count: a sentence end always closes the caption,
                # a comma does once the caption is half full.
                if token.endswith((".", "!", "?", "…")) or (
                    token.endswith((",", ";", ":"))
                    and _spoken_words(group) >= max(2, (max_words + 1) // 2)
                ):
                    flush()
            elif (
                token.endswith((".", "!", "?"))
                and group_end - group_start >= 1.0
                and len(_join_tokens(group)) >= 26
            ):
                flush()
            elif (
                token.endswith((",", ";", ":"))
                and group_end - group_start >= 1.4
                and len(_join_tokens(group)) >= 30
            ):
                flush()
        flush()

    return _without_overlaps(_rebalance_short_cues(
        normalized_subtitles(cues),
        max_words=max_words,
        max_lines=max_lines,
        max_chars=max_chars,
    ))


def _glues_to_previous(token: str) -> bool:
    """Whisper splits « c'est » into « c » + « 'est » and « complet ! » into
    « complet » + « ! »: those tails belong to the previous word."""

    token = token.strip()
    return token.startswith(("'", "’", "-")) or not any(char.isalnum() for char in token)


def _spoken_words(tokens: Iterable[str]) -> int:
    count = 0
    for index, token in enumerate(tokens):
        if any(char.isalnum() for char in token) and not (
            index and _glues_to_previous(token)
        ):
            count += 1
    return count


# A caption shorter than this is a « flash » (V0.4.9.7): Whisper sometimes
# gives three words 200 ms; such a caption is unreadable.
FLASH_CUE_US = 550_000
_LEAD_IN_US = 200_000


def _splittable_before(token: str) -> bool:
    """A caption may start with this token (not « 'est » of « c'est »)."""

    token = token.strip()
    return bool(token) and token[0] not in "'’-.,;:!?…)»" 


def _spread_flash_cues(
    cues: list[SubtitleCue], max_words: int, max_lines: int
) -> list[SubtitleCue]:
    """Give very short captions more time, keeping the word limit.

    Two neighbouring captions of one sentence, one of them a flash, are cut
    again at the point that gives the shortest of the two the most time (or
    joined when they fit in one).  Then a remaining flash may start up to
    200 ms earlier / end later, inside the silence around it.
    """

    if not max_words or len(cues) < 1:
        return cues
    cues = list(cues)
    index = 0
    while index + 1 < len(cues):
        first, second = cues[index], cues[index + 1]
        flash = min(first.end_us - first.start_us, second.end_us - second.start_us) < FLASH_CUE_US
        joined = (
            flash
            and first.words and second.words
            and first.words_match_text() and second.words_match_text()
            and second.start_us - first.end_us <= 250_000
            and not first.text.rstrip().endswith((".", "!", "?", "…"))
        )
        if not joined:
            index += 1
            continue
        words = [*first.words, *second.words]
        texts = [word.text for word in words]
        if _spoken_words(texts) <= max_words:
            cues[index] = SubtitleCue(
                id=first.id, start_us=first.start_us, end_us=second.end_us,
                text=_caption_text(_join_tokens(texts), max_lines), words=words,
            )
            del cues[index + 1]
            continue
        best = None
        for split in range(1, len(words)):
            if not _splittable_before(texts[split]):
                continue
            if _spoken_words(texts[:split]) > max_words or _spoken_words(texts[split:]) > max_words:
                continue
            left = words[split].start_us - words[0].start_us
            right = max(second.end_us, words[-1].end_us) - words[split].start_us
            score = min(left, right)
            # V0.13.6 : jamais « … la | santé mentale » pour gagner 0,1 s.
            score -= round(_weak_penalty(texts[split - 1], 450_000))
            if texts[split - 1].endswith((",", ";", ":", ".", "!", "?")):
                score += 150_000
            if best is None or score > best[0]:
                best = (score, split)
        if best is not None:
            split = best[1]
            boundary = words[split].start_us
            cues[index] = SubtitleCue(
                id=first.id, start_us=first.start_us, end_us=boundary,
                text=_caption_text(_join_tokens(texts[:split]), max_lines), words=words[:split],
            )
            cues[index + 1] = SubtitleCue(
                id=second.id, start_us=boundary, end_us=max(second.end_us, words[-1].end_us),
                text=_caption_text(_join_tokens(texts[split:]), max_lines), words=words[split:],
            )
        index += 1
    # Lead-in / lead-out inside the silence for the flashes that remain.
    for position, cue in enumerate(cues):
        missing = FLASH_CUE_US - (cue.end_us - cue.start_us)
        if missing <= 0:
            continue
        previous = cues[position - 1] if position else None
        previous_end = previous.end_us if previous is not None else 0
        if previous is not None and previous.words:
            # The previous caption may give back the silence after its last
            # word, as long as it stays readable itself.
            spoken_end = max(word.end_us for word in previous.words) + 80_000
            previous_end = max(
                min(previous_end, spoken_end), previous.start_us + FLASH_CUE_US,
            )
            previous_end = min(previous_end, previous.end_us)
        earliest = max(previous_end, cue.start_us - _LEAD_IN_US, 0)
        start = max(earliest, cue.start_us - missing)
        missing -= cue.start_us - start
        if previous is not None and start < previous.end_us:
            previous.end_us = start
        cue.start_us = start
        if missing > 0 and position + 1 < len(cues):
            latest = min(cues[position + 1].start_us, cue.end_us + _LEAD_IN_US)
            cue.end_us = max(cue.end_us, min(latest, cue.end_us + missing))
    return cues


def _without_overlaps(cues: list[SubtitleCue]) -> list[SubtitleCue]:
    """The 120 ms minimum length must never run over the next caption."""

    for current, following in zip(cues, cues[1:]):
        if current.end_us > following.start_us > current.start_us:
            current.end_us = following.start_us
    return cues


# Words that should not END a caption (« le logiciel de | montage ») and words
# that naturally START one (« … | parce que »).  French first, a few English.
_WEAK_ENDINGS = frozenset("""
le la les l un une des du de d au aux à a en dans sur sous par pour avec sans
ce cet cette ces mon ma mes ton ta tes son sa ses notre nos votre vos leur leurs
je j tu il elle on nous vous ils elles me m te t se s ne n y qu très plus
the a an of to in on at for with my your his her their our is are
""".split())
# Mots ambigus (« le son », « il a », « en plus ») : pénalité plus faible.
_AMBIGUOUS_ENDINGS = frozenset("son a plus sa or".split())


def _weak_penalty(word: str, strong: float) -> float:
    bare = _bare(word)
    if bare not in _WEAK_ENDINGS:
        return 0.0
    return strong * 0.45 if bare in _AMBIGUOUS_ENDINGS else strong


_STRONG_STARTS = frozenset("""
et mais ou donc or car parce puis alors ensuite qui que quand lorsque si comme
because and but so then when if which that
""".split())


def _bare(text: str) -> str:
    value = text.casefold().strip().strip(".,;:!?…«»\"()")
    return re.split(r"['’]", value)[0] if re.search(r"['’]$", value) else value


def _best_split(group, max_words: int, max_chars: int, start_of, end_of, text_of):
    """Cut ``group`` (glued words) into captions of at most ``max_words``.

    Dynamic programming over every possible cut: few parts, similar sizes,
    cuts placed in pauses, never after « le / de / pour… », preferably
    before « et / mais / parce que… ».  Captions stay under ``max_chars``
    and 5 seconds whenever possible.
    """

    count = len(group)
    if count <= max_words and (
        len(" ".join(text_of(unit) for unit in group)) <= max_chars
        and end_of(group[-1]) - start_of(group[0]) <= 5.0
    ):
        return [group]
    texts = [text_of(unit) for unit in group]
    target = count / max(1, -(-count // max_words))

    def cut_score(index: int) -> float:  # cut between index-1 and index
        gap = max(0.0, start_of(group[index]) - end_of(group[index - 1]))
        score = min(gap, 0.8) * 12.0
        words_before = texts[index - 1].split()
        if words_before:
            # V0.13.6 : plus fort que la pénalité d'un sous-titre bref
            # (« c'est quoi la | santé mentale ? » à 3 mots).
            score -= _weak_penalty(words_before[-1], 13.0)
        if texts[index - 1].endswith((",", ";", ":")):
            score += 5.0
        elif words_before and _bare(words_before[-1]) in _STRONG_STARTS:
            # « … mais | à part ça » : la conjonction ouvre la suite.
            score -= 9.0
        if _bare(texts[index].split()[0]) in _STRONG_STARTS:
            score += 2.5
        return score

    def chunk_ok(begin: int, end: int) -> bool:
        if end - begin > max_words:
            return False
        if end - begin == 1:
            return True
        return (
            len(" ".join(texts[begin:end])) <= max_chars
            and end_of(group[end - 1]) - start_of(group[begin]) <= 5.0
        )

    negative = float("-inf")
    best = [negative] * (count + 1)
    previous = [0] * (count + 1)
    best[0] = 0.0
    for end in range(1, count + 1):
        for begin in range(max(0, end - max_words), end):
            if best[begin] == negative or not chunk_ok(begin, end):
                continue
            size = end - begin
            score = best[begin] - 6.0  # each extra caption costs
            score -= 1.0 * abs(size - target)
            if size == 1 and count > 1 and not texts[begin].endswith(
                    (",", ";", ":", ".", "!", "?", "…")):
                score -= 7.0  # mot isolé (V0.13.6 : était 3)
            # V0.4.9.7: a caption on screen for less than ~0.55 s is a flash.
            shown = (
                start_of(group[end]) if end < count else end_of(group[-1])
            ) - start_of(group[begin])
            if shown < FLASH_CUE_US / 1_000_000:
                score -= min(8.0, (FLASH_CUE_US / 1_000_000 - shown) * 24.0)
            if begin > 0:
                score += cut_score(begin)
            if score > best[end]:
                best[end] = score
                previous[end] = begin
    if best[count] == negative:  # impossible constraints: plain chunks
        return [group[i:i + max_words] for i in range(0, count, max_words)]
    chunks = []
    end = count
    while end > 0:
        begin = previous[end]
        chunks.append(group[begin:end])
        end = begin
    return chunks[::-1]


def _fixed_word_groups(segments, max_words: int, max_chars: int, append) -> None:
    """Fixed number of words (V0.4.8.4): balanced captions over the whole
    stream, not per Whisper segment.

    1. Whisper tokens are glued into real words (« c' » + « est »).
    2. A silence > 0.8 s or a sentence end closes a phrase.
    3. Comma clauses are merged while they fit in ``max_words``.
    4. Each group is cut in equal parts (7 words, max 3 → 3 + 2 + 2, never
       3 + 3 + 1), more parts if a caption is too long or lasts > 5 s.
    """

    units: list[list[Any]] = []
    for segment in segments:
        for word in getattr(segment, "words", None) or []:
            token = str(getattr(word, "word", "")).strip()
            if not token:
                continue
            if units and _glues_to_previous(token):
                units[-1].append(word)
            else:
                units.append([word])
    if not units:
        return

    def start_of(unit) -> float:
        return float(getattr(unit[0], "start", 0.0))

    def end_of(unit) -> float:
        last = unit[-1]
        return float(getattr(last, "end", getattr(last, "start", 0.0) + 0.12))

    def text_of(unit) -> str:
        return _join_tokens(str(getattr(word, "word", "")).strip() for word in unit)

    sentences: list[list[list[list[Any]]]] = [[[]]]
    previous_end: float | None = None
    for unit in units:
        if previous_end is not None and start_of(unit) - previous_end > 0.8:
            sentences.append([[]])
        sentences[-1][-1].append(unit)
        previous_end = end_of(unit)
        text = text_of(unit)
        if text.endswith((".", "!", "?", "…")):
            sentences.append([[]])
        elif text.endswith((",", ";", ":")):
            sentences[-1].append([])

    def emit(group: list[list[Any]]) -> None:
        for chunk in _best_split(group, max_words, max_chars, start_of, end_of, text_of):
            tokens = [word for unit in chunk for word in unit]
            append(
                start_of(chunk[0]),
                end_of(chunk[-1]),
                " ".join(str(getattr(word, "word", "")).strip() for word in tokens),
                [
                    SubtitleWord(
                        text=str(getattr(word, "word", "")).strip(),
                        start_us=round(float(getattr(word, "start", 0.0)) * 1_000_000),
                        end_us=round(
                            max(
                                float(getattr(word, "end", 0.0)),
                                float(getattr(word, "start", 0.0)) + 0.001,
                            )
                            * 1_000_000
                        ),
                        probability=(
                            None
                            if getattr(word, "probability", None) is None
                            else float(word.probability)
                        ),
                    )
                    for word in tokens
                ],
            )

    for clauses in sentences:
        # V0.13.6 : toute la phrase passe par le découpage optimal (les
        # virgules y sont des coupes favorisées) ; l'ancien regroupement
        # glouton des propositions coupait « la santé | mentale, ».
        whole = [unit for clause in clauses for unit in clause]
        if whole:
            emit(whole)


def _word_units(segments) -> list[list[Any]]:
    units: list[list[Any]] = []
    for segment in segments:
        for word in getattr(segment, "words", None) or []:
            token = str(getattr(word, "word", "")).strip()
            if not token:
                continue
            if units and _glues_to_previous(token):
                units[-1].append(word)
            else:
                units.append([word])
    return units


def _unit_start(unit) -> float:
    return float(getattr(unit[0], "start", 0.0))


def _unit_end(unit) -> float:
    last = unit[-1]
    return float(getattr(last, "end", getattr(last, "start", 0.0) + 0.12))


def _unit_text(unit) -> str:
    return _join_tokens(str(getattr(word, "word", "")).strip() for word in unit)


AUTO_MAX_SECONDS = 5.5
AUTO_MIN_SECONDS = 1.0


def _best_split_auto(group, max_chars: int) -> list:
    """Mode automatique (V0.13.6) : sous-titres de sens complet.

    Programmation dynamique sur toutes les coupes possibles d'un groupe de
    souffle : coupes en fin de phrase et après une virgule favorisées, dans
    les pauses, jamais après « le / de / pour… » ni « et / mais / qui » ;
    chaque sous-titre tient en ``max_chars`` et 5,5 s, et dure si possible
    au moins 1 s.
    """

    count = len(group)
    texts = [_unit_text(unit) for unit in group]
    lengths = [len(text) + 1 for text in texts]
    total = sum(lengths)
    parts = max(1, -(-total // max_chars))
    target = total / parts

    def cut_score(index: int) -> float:
        gap = max(0.0, _unit_start(group[index]) - _unit_end(group[index - 1]))
        score = min(gap, 0.8) * 12.0
        before = texts[index - 1]
        last = _bare(before.split()[-1]) if before.split() else ""
        if before.endswith((".", "!", "?", "…")):
            score += 18.0
        elif before.endswith((",", ";", ":")):
            score += 6.0
        elif last in _WEAK_ENDINGS:
            score -= _weak_penalty(last, 14.0)
        elif last in _STRONG_STARTS:
            score -= 9.0
        if _bare(texts[index].split()[0]) in _STRONG_STARTS:
            score += 3.0
        return score

    negative = float("-inf")
    best = [negative] * (count + 1)
    previous = [0] * (count + 1)
    best[0] = 0.0
    for end in range(1, count + 1):
        size_chars = 0
        for begin in range(end - 1, -1, -1):
            size_chars += lengths[begin]
            duration = _unit_end(group[end - 1]) - _unit_start(group[begin])
            if end - begin > 1 and (size_chars - 1 > max_chars or duration > AUTO_MAX_SECONDS):
                break
            if best[begin] == negative:
                continue
            score = best[begin] - 8.0 - abs(size_chars - target) * 0.12
            shown = (_unit_start(group[end]) if end < count else _unit_end(group[-1])) \
                - _unit_start(group[begin])
            if shown < AUTO_MIN_SECONDS and count > 1:
                score -= (AUTO_MIN_SECONDS - shown) * 10.0
            if begin > 0:
                score += cut_score(begin)
            if score > best[end]:
                best[end] = score
                previous[end] = begin
    chunks = []
    end = count
    while end > 0:
        begin = previous[end]
        chunks.append(group[begin:end])
        end = begin
    return chunks[::-1]


def _auto_word_groups(segments, max_chars: int, append) -> None:
    units = _word_units(segments)
    if not units:
        return
    groups: list[list[list[Any]]] = [[]]
    previous_end: float | None = None
    for unit in units:
        if previous_end is not None and _unit_start(unit) - previous_end > 0.8:
            groups.append([])
        groups[-1].append(unit)
        previous_end = _unit_end(unit)
    for group in groups:
        if not group:
            continue
        for chunk in _best_split_auto(group, max_chars):
            tokens = [word for unit in chunk for word in unit]
            append(
                _unit_start(chunk[0]), _unit_end(chunk[-1]),
                " ".join(str(getattr(word, "word", "")).strip() for word in tokens),
                [
                    SubtitleWord(
                        text=str(getattr(word, "word", "")).strip(),
                        start_us=round(float(getattr(word, "start", 0.0)) * 1_000_000),
                        end_us=round(max(float(getattr(word, "end", 0.0)),
                                         float(getattr(word, "start", 0.0)) + 0.001) * 1_000_000),
                        probability=(None if getattr(word, "probability", None) is None
                                     else float(word.probability)),
                    )
                    for word in tokens
                ],
            )


# Temps de lecture (V0.13.6) : un sous-titre reste un peu après le dernier
# mot, dans le silence qui suit, pour être lu en entier (≈ 17 caractères/s).
READING_CPS = 17.0
_READING_GAP_US = 40_000


def _reading_time(cues: list[SubtitleCue], *, automatic: bool) -> list[SubtitleCue]:
    longest = 700_000 if automatic else 300_000
    minimum = 1_000_000 if automatic else FLASH_CUE_US
    for index, cue in enumerate(cues):
        chars = len(cue.text.replace("\n", " "))
        wanted = max(minimum, round(chars / READING_CPS * 1_000_000))
        missing = wanted - (cue.end_us - cue.start_us)
        if missing <= 0:
            continue
        limit = cues[index + 1].start_us - _READING_GAP_US if index + 1 < len(cues) else None
        end = cue.end_us + min(missing, longest)
        if limit is not None:
            end = min(end, max(cue.end_us, limit))
        cue.end_us = end
    return cues


def _cue_word_count(cue: SubtitleCue) -> int:
    if cue.words:
        return _spoken_words(word.text for word in cue.words)
    return _spoken_words(cue.text.split())


def _rebalance_short_cues(
    cues: list[SubtitleCue],
    *,
    max_words: int = 0,
    max_lines: int = 2,
    max_chars: int = 76,
) -> list[SubtitleCue]:
    """Avoid isolated word fragments created by timestamp/length boundaries."""

    balanced: list[SubtitleCue] = []
    for cue in cues:
        duration_us = cue.end_us - cue.start_us
        can_join_previous = bool(balanced) and cue.start_us - balanced[-1].end_us <= 250_000
        if can_join_previous and max_words:
            previous = balanced[-1]
            # The chosen word count is a promise: only lone fragments shorter
            # than a blink are merged, and never beyond the limit.
            can_join_previous = (
                _cue_word_count(previous) + _cue_word_count(cue) <= max_words
                and duration_us < 300_000
                and not previous.text.rstrip().endswith((".", "!", "?", "…"))
            )
        elif can_join_previous:
            can_join_previous = duration_us < 700_000 or len(cue.text) < 12
        if can_join_previous and len(
            _normalize_transcript_text(f"{balanced[-1].text} {cue.text}")
        ) <= max_chars + 12:
            previous = balanced[-1]
            balanced[-1] = SubtitleCue(
                id=previous.id,
                start_us=previous.start_us,
                end_us=cue.end_us,
                text=_caption_text(f"{previous.text} {cue.text}", max_lines),
                words=[*previous.words, *cue.words],
            )
        else:
            balanced.append(cue)
    return balanced


def regroup_subtitle_cues(
    cues: list[SubtitleCue],
    *,
    duration_us: int,
    max_words: int = 0,
    max_lines: int = 2,
) -> list[SubtitleCue]:
    """Re-cut existing captions with their stored word timings (no Whisper).

    Captions whose words no longer match their text (edited by hand, imported
    SRT) are kept exactly as they are and act as boundaries.
    """

    ordered = sorted(cues, key=lambda cue: (cue.start_us, cue.end_us))
    result: list[SubtitleCue] = []
    run: list[SubtitleWord] = []
    run_speaker = [""]

    def flush_run() -> None:
        if not run:
            return
        first_new = len(result)
        segment = SimpleNamespace(
            start=run[0].start_us / 1_000_000,
            end=run[-1].end_us / 1_000_000,
            text=" ".join(word.text for word in run),
            words=[
                SimpleNamespace(
                    word=word.text,
                    start=word.start_us / 1_000_000,
                    end=word.end_us / 1_000_000,
                    probability=word.probability,
                )
                for word in run
            ],
        )
        result.extend(
            cues_from_whisper_segments(
                [segment],
                duration_us=duration_us,
                max_words=max_words,
                max_lines=max_lines,
            )
        )
        # V0.13.3 : une phrase ne mélange jamais deux personnes.
        for new_cue in result[first_new:]:
            new_cue.speaker = run_speaker[0]
        run.clear()

    for cue in ordered:
        if cue.words_match_text():
            if run and cue.speaker != run_speaker[0]:
                flush_run()
            run_speaker[0] = cue.speaker
            run.extend(cue.words)
        else:
            flush_run()
            result.append(cue)
    flush_run()
    # Own looks (V0.4.9.11) follow the words: a new caption takes the look
    # of the caption its first word came from.
    looks = {
        (word.start_us, word.text): cue.look
        for cue in ordered if cue.look for word in cue.words
    }
    if looks:
        for cue in result:
            if cue.words and not cue.look:
                look = looks.get((cue.words[0].start_us, cue.words[0].text))
                if look:
                    cue.look = dict(look)
    return normalized_subtitles(result)


class TranscriptionService:
    """Render the current edit and transcribe it locally with Faster-Whisper."""

    def __init__(
        self,
        *,
        model_size: str = FAST_MODEL,
        model_directory: Path | None = None,
        export_engine: ExportEngine | None = None,
        model_factory: Callable[..., Any] | None = None,
    ) -> None:
        self.model_size = str(model_size)
        self.model_directory = model_directory or default_model_directory()
        self.export_engine = export_engine or ExportEngine()
        self._model_factory = model_factory
        self._model: Any | None = None
        # V0.13.0 : langue de la dernière transcription (choisie ou détectée).
        self.last_language = ""
        self.last_language_probability: float | None = None
        # V0.13.1 : écrire les « euh » (pour le montage par le texte).
        self.keep_fillers = False
        # V0.13.4 : prénoms, titres, mots rares que Whisper doit reconnaître.
        self.vocabulary = ""
        # V0.16.1 : paroles d'une chanson (pas de filtre de silence : un chant
        # n'est pas de la parole pour le détecteur de voix).
        self.lyrics_mode = False

    def cancel(self) -> None:
        self.export_engine.cancel()

    @staticmethod
    def _no_render(*_args, **_kwargs) -> None:
        return None

    def _direct_audio(self, project: Project, cancel=None, progress_callback=None):
        """Son mono 16 kHz du montage, sans passer par le rendu complet (V1.3.0)."""

        from cuvio.infrastructure.ffmpeg_tools import FFmpegTools
        from cuvio.services.fast_audio_mix import fast_mix

        if self.lyrics_mode:
            legacy = self._lyrics_audio(project)
            if legacy is not None:
                return legacy
        tools = getattr(self.export_engine, "tools", None)
        ffmpeg = getattr(tools, "ffmpeg", None) or FFmpegTools.locate().ffmpeg
        try:
            return fast_mix(
                project, ffmpeg, cancel=cancel, normalize=not self.lyrics_mode,
                progress=(lambda fraction: progress_callback(
                    round(fraction * 25), f"Préparation de l’audio… {round(fraction * 100)} %"))
                if progress_callback else None)
        except Exception as exc:  # noqa: BLE001 - repli : rendu complet
            diagnostic_log("fast_audio_mix_failed", level="WARNING", error=repr(exc)[:300])
            return None

    def _lyrics_audio(self, project: Project):
        """Son de la musique seule, mono 16 kHz, placé à son temps dans la
        séquence (silence avant). None : on garde le mixage habituel."""

        import subprocess

        import numpy as np

        from cuvio.infrastructure.ffmpeg_tools import HIDDEN_PROCESS_FLAGS, FFmpegTools

        clips = list(project.timeline.clips)
        if len(clips) != 1 or abs(float(clips[0].speed_percent) - 100.0) > 0.01:
            return None
        clip = clips[0]
        media = project.media.get(clip.media_id)
        tools = getattr(self.export_engine, "tools", None)
        ffmpeg = getattr(tools, "ffmpeg", None) or FFmpegTools.locate().ffmpeg
        if media is None or not ffmpeg:
            return None
        started = time.monotonic()
        command = [
            ffmpeg, "-hide_banner", "-loglevel", "error", "-nostdin",
            "-ss", f"{clip.source_in_us / 1_000_000:.6f}",
            "-t", f"{clip.source_duration_us / 1_000_000:.6f}",
            "-i", media.source_path, "-vn", "-ac", "1", "-ar", str(WHISPER_SAMPLE_RATE),
            "-f", "f32le", "pipe:1",
        ]
        try:
            done = subprocess.run(command, capture_output=True, timeout=180,
                                  creationflags=HIDDEN_PROCESS_FLAGS)
        except (OSError, subprocess.SubprocessError):
            return None
        if done.returncode != 0 or len(done.stdout) < 4 * WHISPER_SAMPLE_RATE // 10:
            return None
        samples = np.frombuffer(done.stdout, np.float32)
        lead = int(max(0, clip.timeline_start_us) * WHISPER_SAMPLE_RATE / 1_000_000)
        if lead:
            samples = np.concatenate([np.zeros(lead, np.float32), samples])
        diagnostic_log("lyrics_audio_loaded", seconds=round(len(samples) / WHISPER_SAMPLE_RATE, 2),
                       elapsed_ms=round((time.monotonic() - started) * 1000))
        return np.ascontiguousarray(samples, dtype=np.float32)

    def set_profile(self, profile: str) -> None:
        settings = TRANSCRIPTION_PROFILES.get(str(profile))
        if settings is not None and settings["model"] != self.model_size:
            self.model_size = settings["model"]
            self._model = None

    def _adapt_to_hardware(self, progress_callback=None) -> None:
        """V1.3.0 : « Précis » (large-v3, 32 couches de décodage) sur un PC sans carte
        NVIDIA prenait 5 à 10 fois plus de temps que « Rapide » (large-v3-turbo, même
        oreille, 4 couches) pour un gain minime : sans CUDA, Cuvio prend « Rapide »."""

        if self._model_factory is not None or self.model_size != FRENCH_HIGH_ACCURACY_MODEL:
            return
        if os.environ.get("CUVIO_TRANSCRIPTION_KEEP_MODEL") == "1":
            return
        if os.environ.get("CUVIO_TRANSCRIPTION_CPU") == "1":
            device = "cpu"
        else:
            try:
                device = transcription_device()[0]
            except Exception:  # noqa: BLE001
                device = "cpu"
        if device == "cuda":
            return
        self.model_size = FAST_MODEL
        self._model = None
        self.hardware_note = ("Pas de carte NVIDIA : qualité « Rapide » utilisée "
                              "(même écoute, bien plus rapide sur ce PC).")
        diagnostic_log("transcription_model_adapted", model=FAST_MODEL, reason="no_cuda")
        if progress_callback:
            progress_callback(28, self.hardware_note)

    hardware_note = ""

    def _precise(self) -> bool:
        return self.model_size == TRANSCRIPTION_PROFILES["precise"]["model"]

    def _profile_settings(self) -> dict[str, Any]:
        for settings in TRANSCRIPTION_PROFILES.values():
            if settings["model"] == self.model_size:
                return settings
        return {"model": self.model_size, "beam_size": FRENCH_BEAM_SIZE, "patience": 1.0}

    def preload(self) -> bool:
        """Load the model ahead of time if it is already on disk."""

        if self._model_factory is None and not model_is_downloaded(
            self.model_size, self.model_directory
        ):
            return False
        try:
            self._load_model()
        except Exception as exc:  # noqa: BLE001 - the real run will report it
            diagnostic_log("transcription_preload_failed", level="WARNING", error=repr(exc))
            return False
        return True

    def transcribe_project(
        self,
        project: Project,
        *,
        language: str | None = "fr",
        progress_callback: TranscriptionProgress | None = None,
        cancel_event: threading.Event | None = None,
    ) -> list[SubtitleCue]:
        started = time.monotonic()
        cancel = cancel_event or threading.Event()
        diagnostic_log(
            "transcription_started",
            project_id=project.id,
            duration_us=project.timeline.duration_us,
            model=self.model_size,
            language=language or "auto",
        )
        try:
            with tempfile.TemporaryDirectory(prefix="cutdeck_transcription_", ignore_cleanup_errors=True) as folder:
                audio_path = Path(folder) / "timeline.wav"
                # V1.3.0 : le son du montage est mixé directement (chaque clip décodé
                # seul) pour toutes les transcriptions, plus seulement les paroles :
                # 86 s -> quelques secondes chez Clément, bien plus sur un PC modeste.
                direct = self._direct_audio(project, cancel, progress_callback)
                (self._no_render if direct is not None else self.export_engine.render_audio_mix)(
                    project,
                    audio_path,
                    progress_callback=(
                        lambda percent, _message: progress_callback(
                            round(percent * 0.25),
                            f"Préparation de l’audio… {round(percent)} %",
                        )
                        if progress_callback
                        else None
                    ),
                    cancel_event=cancel,
                )
                self._raise_if_cancelled(cancel)
                # V0.13.3.2 : le son est lu par Cuvio et donné à Whisper déjà
                # décodé. faster-whisper l'ouvrait avec PyAV et un argument
                # (« metadata_errors ») que PyAV 19 n'accepte plus.
                audio_path = direct if direct is not None else load_whisper_audio(audio_path)
                if progress_callback:
                    progress_callback(
                        28,
                        "Préparation du modèle de transcription…"
                        if self._model is not None or model_is_downloaded(
                            self.model_size, self.model_directory
                        )
                        else "Téléchargement du modèle (une seule fois)…",
                    )
                self._adapt_to_hardware(progress_callback)
                load_started = time.monotonic()
                model = self._load_model()
                load_ms = round((time.monotonic() - load_started) * 1_000)
                decode_started = time.monotonic()
                self._raise_if_cancelled(cancel)
                if progress_callback:
                    progress_callback(40, "Transcription de la parole…")
                profile = self._profile_settings()
                # V0.13.0 : langue détectée d'abord (fenêtre de 30 s), pour
                # appliquer l'indice de ponctuation de cette langue.
                self.last_language = language or ""
                self.last_language_probability = None
                # V1.4.0 : carte de la parole (YAMNet + Silero) : la voix sous une
                # musique ou un bruit de fond n'est plus sautée.
                speech_plan = self._speech_plan(audio_path, progress_callback)
                if not language:
                    detected = self._detect_language(
                        model, _speech_sample(audio_path, speech_plan) if speech_plan
                        else audio_path)
                    if detected:
                        language, self.last_language_probability = detected
                        self.last_language = language
                        if progress_callback:
                            from cuvio.core.subtitle_languages import language_name

                            progress_callback(
                                40, f"Langue détectée : {language_name(language)}")
                decode_options = {
                    "language": language,
                    "task": "transcribe",
                    "beam_size": profile["beam_size"],
                    "patience": profile["patience"],
                    "temperature": 0,
                    "vad_filter": True,
                    # V0.13.4 : seuil abaissé (0,5 par défaut) : une voix plus
                    # loin du micro ou sous la musique n'était pas transcrite.
                    "vad_parameters": dict(SENSITIVE_VAD_PARAMETERS if SENSITIVE_MODE
                                           else VAD_PARAMETERS),
                    "word_timestamps": True,
                    # Re-reading the previous sentence slows decoding and is
                    # the usual cause of repeated/looping captions.
                    "condition_on_previous_text": False,
                    "compression_ratio_threshold": 2.4,
                    "log_prob_threshold": -1.0,
                    "no_speech_threshold": 0.8 if SENSITIVE_MODE else 0.6,
                }
                if speech_plan is not None:
                    regions, smap = speech_plan
                    decode_options["vad_filter"] = False
                    decode_options.pop("vad_parameters", None)
                    decode_options["_regions"] = regions
                    decode_options["_speech_map"] = smap
                    if smap.background_share >= 0.3:
                        # Voix couverte : Whisper doute plus souvent, on garde ses mots.
                        decode_options["no_speech_threshold"] = 0.85
                        decode_options["log_prob_threshold"] = -1.2
                if self.lyrics_mode:
                    decode_options["vad_filter"] = False
                    decode_options.pop("vad_parameters", None)
                    decode_options["no_speech_threshold"] = 0.95
                    decode_options["log_prob_threshold"] = -1.6
                # V1.7.0 : plus d'indice de ponctuation (« Bonjour à tous ! … C'est
                # parti. ») répété à chaque fenêtre : Whisper le recopiait (« C'est
                # parti. » inventé) ou remplaçait 30 s de vraie parole par « Sous-titrage
                # ST' 501 » (vidéo de Romane chez Clément : 27 à 57 s sans sous-titres).
                # Les passages courts (≤ 20 s, coupés aux pauses) donnent la ponctuation.
                # V1.10.0 : sans indice, « Rapide » rendait tout en minuscules sans
                # ponctuation (mesuré chez Clément). Un indice court, sans phrase à
                # recopier, est donné seulement sur des passages où l'on parle.
                punctuation = ""
                if speech_plan is not None and not self.lyrics_mode:
                    punctuation = soft_punctuation_hint(language)
                    if punctuation:
                        decode_options["_punctuation"] = punctuation
                if self.keep_fillers:
                    hint = FILLER_HINTS.get(language or "", FILLER_HINTS["en"])
                    decode_options["hotwords"] = (
                        decode_options.get("hotwords", "") + " " + hint).strip()
                vocabulary = vocabulary_hint(self.vocabulary)
                if vocabulary:
                    # Répété à chaque fenêtre de 30 s, comme l'indice de
                    # ponctuation : Whisper écrit ces mots tels quels.
                    decode_options["hotwords"] = (
                        decode_options.get("hotwords", "") + " " + vocabulary).strip()
                # « Précis » : décodage à la suite, chaque fenêtre garde tout
                # son contexte (les lots perdaient des mots, V0.13.4).
                batched = not self._precise() and project.timeline.duration_us >= (
                    BATCHED_MIN_DURATION_GPU_US
                    if getattr(self, "_device", "cpu") == "cuda"
                    else BATCHED_MIN_DURATION_US
                )
                device = getattr(self, "_device", "cpu")
                diagnostic_log(
                    "transcription_decode_started",
                    model=self.model_size,
                    language=language or "auto",
                    beam_size=profile["beam_size"],
                    punctuation_hint="hotwords" in decode_options,
                    patience=profile["patience"],
                    audio_profile="french_voice_v2",
                    device=device,
                    batched=batched,
                    model_load_ms=load_ms,
                )
                def run(model: Any, device: str) -> tuple[list[Any], Any]:
                    segments, info = self._decode(
                        model, audio_path, decode_options, batched, device
                    )
                    consumed: list[Any] = []
                    for segment in segments:
                        self._raise_if_cancelled(cancel)
                        if is_hallucination(segment) or _unsupported(segment, speech_plan) \
                                or copies_hint(segment, punctuation):
                            diagnostic_log("transcription_hallucination_dropped",
                                           text=str(getattr(segment, "text", ""))[:120])
                            continue
                        consumed.append(segment)
                        end_seconds = max(0.0, float(getattr(segment, "end", 0.0)))
                        ratio = min(
                            1.0,
                            end_seconds * 1_000_000 / max(1, project.timeline.duration_us),
                        )
                        if progress_callback:
                            elapsed = time.monotonic() - decode_started
                            remaining = (
                                elapsed / ratio - elapsed if ratio > 0.05 else None
                            )
                            suffix = (
                                f" — encore ~{max(1, round(remaining))} s"
                                if remaining is not None
                                else ""
                            )
                            progress_callback(
                                min(98, 40 + round(ratio * 58)),
                                f"Transcription… {round(ratio * 100)} %{suffix}",
                            )
                    recovered = self._recover_gaps(model, audio_path, consumed, speech_plan,
                                                   decode_options)
                    if recovered:
                        consumed = sorted(consumed + recovered,
                                          key=lambda item: float(getattr(item, "start", 0.0)))
                    return consumed, info

                try:
                    consumed, info = run(model, device)
                except TranscriptionError:
                    raise
                except Exception as exc:  # noqa: BLE001
                    if device != "cuda":
                        raise
                    global _CUDA_DISABLED
                    _CUDA_DISABLED = True
                    diagnostic_log(
                        "transcription_gpu_fallback", level="WARNING", error=repr(exc)
                    )
                    with _MODEL_LOCK:
                        _LOADED_MODEL.clear()
                    self._model = None
                    if progress_callback:
                        progress_callback(30, "Carte graphique indisponible : passage au processeur…")
                    model = self._load_model()
                    device = "cpu"
                    decode_started = time.monotonic()
                    consumed, info = run(model, device)
                consumed = polish_segments(consumed, self.last_language or language or "")
                cues = cues_from_whisper_segments(
                    consumed,
                    duration_us=project.timeline.duration_us,
                    max_words=getattr(project.subtitle_track, "max_words", 0),
                    max_lines=getattr(project.subtitle_track, "max_lines", 2),
                )
                if not self.last_language and getattr(info, "language", None):
                    self.last_language = str(info.language)
                quality = _transcription_quality(consumed)
                if progress_callback:
                    progress_callback(100, f"{len(cues)} sous-titre(s) créé(s).")
                diagnostic_log(
                    "transcription_decode_completed",
                    model=self.model_size,
                    quality=quality,
                    segments=_segment_diagnostics(consumed),
                )
                audio_seconds = project.timeline.duration_us / 1_000_000
                decode_seconds = time.monotonic() - decode_started
                diagnostic_log(
                    "transcription_completed",
                    project_id=project.id,
                    model=self.model_size,
                    model_load_ms=load_ms,
                    decode_ms=round(decode_seconds * 1_000),
                    speed_x_realtime=round(audio_seconds / max(0.001, decode_seconds), 2),
                    requested_language=language or "auto",
                    detected_language=getattr(info, "language", None),
                    language_probability=getattr(info, "language_probability", None),
                    source_segment_count=len(consumed),
                    subtitle_count=len(cues),
                    average_word_probability=quality["average_word_probability"],
                    low_confidence_word_count=quality["low_confidence_word_count"],
                    elapsed_ms=round((time.monotonic() - started) * 1_000),
                )
                return cues
        except ExportError as exc:
            diagnostic_log(
                "transcription_failed",
                level="ERROR",
                stage="audio_render",
                error=repr(exc),
            )
            raise TranscriptionError(str(exc)) from exc
        except TranscriptionError:
            raise
        except Exception as exc:
            diagnostic_log(
                "transcription_failed",
                level="ERROR",
                stage="whisper",
                error=repr(exc),
                elapsed_ms=round((time.monotonic() - started) * 1_000),
            )
            raise TranscriptionError(
                "La transcription a échoué. Consultez le diagnostic Cuvio.\n\n"
                f"{exc}"
            ) from exc

    def _detect_language(self, model: Any, audio_path: Any) -> tuple[str, float] | None:
        """(code, probabilité) de la langue parlée, ou None (V0.13.0)."""

        try:
            _segments, info = model.transcribe(
                _whisper_input(audio_path), language=None, task="transcribe", vad_filter=True,
                without_timestamps=True, beam_size=1,
            )
            code = str(getattr(info, "language", "") or "")
            probability = float(getattr(info, "language_probability", 0.0) or 0.0)
        except Exception as exc:  # noqa: BLE001 - la transcription détectera elle-même
            diagnostic_log("transcription_language_detection_failed", level="WARNING",
                           error=repr(exc))
            return None
        diagnostic_log("transcription_language_detected", language=code,
                       probability=round(probability, 3),
                       confident=probability >= LANGUAGE_CONFIDENCE)
        return (code, probability) if code else None

    def _speech_plan(self, audio: Any, progress_callback=None):
        """(passages parlés, carte YAMNet) ou None : on garde alors le filtre de
        silence de Whisper. Seulement avec le vrai modèle (les essais simulés gardent
        l'ancien chemin) et hors paroles de musique."""

        import numpy as np

        if self._model_factory is not None or self.lyrics_mode:
            return None
        if os.environ.get("CUVIO_SPEECH_MAP") == "0" or not isinstance(audio, np.ndarray):
            return None
        started = time.monotonic()
        try:
            from faster_whisper.vad import VadOptions, get_speech_timestamps

            from cuvio.services.audio_kind import speech_map, speech_regions

            if progress_callback:
                progress_callback(30, "Repérage de la parole (même sous la musique)…")
            parameters = SENSITIVE_VAD_PARAMETERS if SENSITIVE_MODE else VAD_PARAMETERS
            silero = [(c["start"] / WHISPER_SAMPLE_RATE, c["end"] / WHISPER_SAMPLE_RATE)
                      for c in get_speech_timestamps(audio, VadOptions(**parameters))]
            smap = speech_map(audio)
            duration = audio.size / WHISPER_SAMPLE_RATE
            regions = speech_regions(smap, duration, extra=silero)
        except Exception as exc:  # noqa: BLE001 - modèle absent : ancien chemin
            diagnostic_log("transcription_speech_map_failed", level="WARNING", error=repr(exc)[:300])
            return None
        if not regions:
            return None
        covered = sum(b - a for a, b in regions)
        diagnostic_log(
            "transcription_speech_map", regions=len(regions), speech_s=round(covered, 1),
            silero_s=round(sum(b - a for a, b in silero), 1), duration_s=round(duration, 1),
            background_share=round(smap.background_share, 2),
            elapsed_ms=round((time.monotonic() - started) * 1000))
        return regions, smap

    def _decode(self, model: Any, audio_path: Any, options: dict[str, Any], batched: bool, device: str):
        options = dict(options)
        regions = options.pop("_regions", None)
        smap = options.pop("_speech_map", None)
        punctuation = options.pop("_punctuation", "")
        if batched:
            # « Rapide » : pas d'indice. Mesuré chez Clément : avec l'indice, un lot de
            # 28 s partait en boucle (« ........ ») et la transcription de 66 s passait
            # de 22 s à 93 s. Un lot tient en ~150 jetons : au-delà, il est arrêté
            # (puis relu comme un trou).
            options.setdefault("max_new_tokens", BATCH_MAX_NEW_TOKENS)
        flat: list[float] | None = None
        if regions:
            from cuvio.services.audio_kind import MAX_CHUNK_S, split_for_batches

            pieces = split_for_batches(
                regions, smap, limit_s=MAX_CHUNK_S if batched else SEQUENTIAL_CHUNK_S,
                audio=audio_path if hasattr(audio_path, "dtype") else None)
            flat = [float(value) for pair in pieces for value in pair]
            if batched:
                # V1.7.0 : en SECONDES (faster-whisper multiplie par 16 000) ; des
                # échantillons faisaient échouer « Rapide » à chaque fois.
                options["clip_timestamps"] = [
                    {"start": float(a), "end": float(b)} for a, b in pieces]
            else:
                options["clip_timestamps"] = flat
                if punctuation and hasattr(audio_path, "dtype"):
                    # V1.10.0 : à la suite, Whisper ne lit l'indice qu'au tout début ;
                    # chaque passage est donc lu seul, avec l'indice (mesuré chez
                    # Clément : ponctuation tenue sur 5 min de vlog, 3 fois plus vite).
                    options.pop("clip_timestamps", None)
                    return _piecewise(model, audio_path, pieces, options, punctuation), None
        if batched:
            try:
                from faster_whisper import BatchedInferencePipeline

                pipeline = BatchedInferencePipeline(model=model)
                batched_options = dict(options)
                batched_options.pop("patience", None)
                batched_options.pop("condition_on_previous_text", None)
                return pipeline.transcribe(
                    _whisper_input(audio_path),
                    # 8 fits the 4 GB of a GTX 1650 with large-v3-turbo.
                    batch_size=GPU_BATCH_SIZE if device == "cuda" else 4,
                    **batched_options,
                )
            except Exception as exc:  # noqa: BLE001 - fall back to sequential
                diagnostic_log(
                    "transcription_batched_unavailable", level="WARNING", error=repr(exc)
                )
                if flat is not None:
                    options["clip_timestamps"] = flat  # forme attendue à la suite
        return model.transcribe(_whisper_input(audio_path), **options)

    def _recover_gaps(self, model: Any, audio_path: Any, consumed: list[Any], plan,
                      options: dict[str, Any]) -> list[Any]:
        """V1.7.0 : de la parole repérée mais sans sous-titre est retranscrite seule.

        Whisper remplace parfois une fenêtre entière de vraie parole par une phrase
        inventée (filtrée ensuite) : 30 s manquaient au milieu d'une vidéo de 66 s.
        Chaque trou est relu en passages courts, sans indice, avec repli de température."""

        if not plan:
            return []
        gaps = missing_speech(consumed, plan)
        if not gaps:
            return []
        from cuvio.services.audio_kind import split_for_batches

        regions, smap = plan
        pieces = split_for_batches(gaps, smap, limit_s=GAP_CHUNK_S,
                                   audio=audio_path if hasattr(audio_path, "dtype") else None)
        retry = {key: value for key, value in options.items() if not key.startswith("_")}
        retry.update(
            clip_timestamps=[float(v) for pair in pieces for v in pair],
            vad_filter=False, condition_on_previous_text=False,
            temperature=(0.0, 0.2, 0.4, 0.6), word_timestamps=True)
        retry.pop("vad_parameters", None)
        retry.pop("initial_prompt", None)
        if not self.keep_fillers and not vocabulary_hint(self.vocabulary):
            retry.pop("hotwords", None)
        started = time.monotonic()
        recovered: list[Any] = []
        try:
            segments, _info = model.transcribe(_whisper_input(audio_path), **retry)
            for segment in segments:
                start = float(getattr(segment, "start", 0.0) or 0.0)
                end = float(getattr(segment, "end", start) or start)
                if is_hallucination(segment) or _unsupported(segment, plan):
                    continue
                if any(a - 0.5 <= start and end <= b + 0.5 for a, b in gaps):
                    recovered.append(segment)
        except Exception as exc:  # noqa: BLE001 - le premier passage reste valable
            diagnostic_log("transcription_gap_retry_failed", level="WARNING", error=repr(exc)[:300])
            return []
        diagnostic_log(
            "transcription_gaps_recovered", gaps=[[round(a, 2), round(b, 2)] for a, b in gaps],
            recovered=len(recovered), elapsed_ms=round((time.monotonic() - started) * 1000))
        return recovered

    def _load_model(self) -> Any:
        """Load once and keep it for the whole session (shared by all runs)."""

        if self._model is not None:
            return self._model
        with _MODEL_LOCK:
            cached = _LOADED_MODEL.get(self.model_size)
            if cached is not None and self._model_factory is None:
                self._model, self._device = cached
                return self._model
            factory = self._model_factory
            if factory is None:
                # Must run before faster_whisper imports CTranslate2.
                if os.environ.get("CUVIO_TRANSCRIPTION_CPU") != "1":
                    prepare_cuda_runtime()
                try:
                    from faster_whisper import WhisperModel
                except ImportError as exc:
                    raise TranscriptionError(
                        "Le moteur de transcription n’est pas installé. "
                        "Relancez INSTALLER_CUVIO.bat."
                    ) from exc
                factory = WhisperModel
            self.model_directory.mkdir(parents=True, exist_ok=True)
            threads = max(1, min(16, os.cpu_count() or 4))
            device, compute_type = (
                ("cpu", "int8") if self._model_factory is not None else transcription_device()
            )
            started = time.monotonic()
            downloaded = model_is_downloaded(self.model_size, self.model_directory)
            # Already on disk (shared by every Cuvio version): no network
            # round-trip to Hugging Face at each launch.
            offline = (
                {"local_files_only": True}
                if downloaded and self._model_factory is None
                else {}
            )
            diagnostic_log(
                "transcription_model_load_started",
                model=self.model_size,
                directory=str(self.model_directory),
                device=device,
                compute_type=compute_type,
                cpu_threads=threads,
                downloaded=downloaded,
            )
            try:
                model = factory(
                    self.model_size,
                    device=device,
                    compute_type=compute_type,
                    cpu_threads=threads,
                    num_workers=1,
                    download_root=str(self.model_directory),
                    **offline,
                )
            except Exception as exc:  # noqa: BLE001
                if device == "cpu":
                    raise
                model = None
                last_error = exc
                if compute_type != "float16":
                    # int8_float16 refused by this GPU: plain float16 first.
                    diagnostic_log("transcription_int8_fallback", level="WARNING", error=repr(exc))
                    try:
                        compute_type = "float16"
                        model = factory(
                            self.model_size, device=device, compute_type=compute_type,
                            cpu_threads=threads, num_workers=1,
                            download_root=str(self.model_directory), **offline,
                        )
                    except Exception as second:  # noqa: BLE001
                        last_error = second
                        model = None
            if model is None and device != "cpu":
                # A GPU without a working CUDA/cuDNN runtime: use the CPU.
                diagnostic_log(
                    "transcription_gpu_fallback", level="WARNING", error=repr(last_error)
                )
                device, compute_type = "cpu", "int8"
                model = factory(
                    self.model_size,
                    device=device,
                    compute_type=compute_type,
                    cpu_threads=threads,
                    num_workers=1,
                    download_root=str(self.model_directory),
                    **offline,
                )
            if self._model_factory is None:
                # Only one Whisper model in memory at a time.
                _LOADED_MODEL.clear()
                _LOADED_MODEL[self.model_size] = (model, device)
            self._model = model
            self._device = device
            diagnostic_log(
                "transcription_model_ready",
                model=self.model_size,
                device=device,
                load_ms=round((time.monotonic() - started) * 1_000),
            )
            return self._model

    @staticmethod
    def _raise_if_cancelled(cancel_event: threading.Event) -> None:
        if cancel_event.is_set():
            diagnostic_log("transcription_cancelled")
            raise TranscriptionError("Transcription annulée.")


def _transcription_quality(segments: Iterable[Any]) -> dict[str, Any]:
    probabilities: list[float] = []
    for segment in segments:
        for word in list(getattr(segment, "words", None) or []):
            probability = getattr(word, "probability", None)
            if probability is not None:
                probabilities.append(max(0.0, min(1.0, float(probability))))
    average = sum(probabilities) / len(probabilities) if probabilities else None
    return {
        "word_count": len(probabilities),
        "average_word_probability": round(average, 4) if average is not None else None,
        "low_confidence_word_count": sum(value < 0.55 for value in probabilities),
    }


def _segment_diagnostics(segments: Iterable[Any]) -> list[dict[str, Any]]:
    details: list[dict[str, Any]] = []
    for segment in list(segments)[:250]:
        words = list(getattr(segment, "words", None) or [])
        details.append(
            {
                "start": round(float(getattr(segment, "start", 0.0)), 3),
                "end": round(float(getattr(segment, "end", 0.0)), 3),
                "text": _normalize_transcript_text(getattr(segment, "text", "")),
                "avg_logprob": getattr(segment, "avg_logprob", None),
                "no_speech_prob": getattr(segment, "no_speech_prob", None),
                "compression_ratio": getattr(segment, "compression_ratio", None),
                "words": [
                    {
                        "start": round(float(getattr(word, "start", 0.0)), 3),
                        "end": round(float(getattr(word, "end", 0.0)), 3),
                        "text": _normalize_transcript_text(getattr(word, "word", "")),
                        "probability": getattr(word, "probability", None),
                    }
                    for word in words[:500]
                ],
            }
        )
    return details


__all__ = [
    "TranscriptionError",
    "TranscriptionService",
    "FRENCH_HIGH_ACCURACY_MODEL",
    "FAST_MODEL",
    "TRANSCRIPTION_PROFILES",
    "DEFAULT_TRANSCRIPTION_PROFILE",
    "transcription_device",
    "model_is_downloaded",
    "cues_from_whisper_segments",
    "regroup_subtitle_cues",
    "default_model_directory",
]


WHISPER_SAMPLE_RATE = 16_000


def _shifted(item: Any, offset: float) -> Any:
    import dataclasses

    changes = {"start": float(item.start) + offset, "end": float(item.end) + offset}
    words = getattr(item, "words", None)
    if words:
        changes["words"] = [_shifted(word, offset) for word in words]
    if dataclasses.is_dataclass(item):
        return dataclasses.replace(item, **changes)
    if hasattr(item, "_replace"):
        return item._replace(**changes)
    for key, value in changes.items():
        setattr(item, key, value)
    return item


def _piecewise(model: Any, audio: Any, pieces, options: dict[str, Any], prompt: str):
    """Passages lus un à un, chacun avec ``prompt`` comme début de contexte."""

    for start, end in pieces:
        a, b = int(start * WHISPER_SAMPLE_RATE), int(end * WHISPER_SAMPLE_RATE)
        if b - a < WHISPER_SAMPLE_RATE // 5:
            continue
        segments, _info = model.transcribe(audio[a:b], initial_prompt=prompt, **options)
        for segment in segments:
            yield _shifted(segment, float(start))


def _whisper_input(audio: Any) -> Any:
    """Tableau numpy tel quel, chemin converti en texte."""

    return audio if hasattr(audio, "dtype") else str(audio)


def _speech_sample(audio: Any, plan, limit_s: float = 30.0):
    """Les 30 premières secondes de parole, mises bout à bout : la langue est
    reconnue sur la voix, pas sur l'intro musicale (V1.4.0)."""

    import numpy as np

    regions = plan[0] if plan else []
    parts, total = [], 0
    for start, end in regions:
        a, b = int(start * WHISPER_SAMPLE_RATE), int(end * WHISPER_SAMPLE_RATE)
        piece = audio[a:b]
        parts.append(piece)
        total += piece.size
        if total >= limit_s * WHISPER_SAMPLE_RATE:
            break
    return np.ascontiguousarray(np.concatenate(parts), np.float32) if parts else audio


SEQUENTIAL_CHUNK_S = 20.0   # V1.7.0 : passages lus à la suite (coupés aux pauses)
GAP_CHUNK_S = 15.0          # relecture d'un trou
BATCH_MAX_NEW_TOKENS = 224
MIN_GAP_S = 2.0


def missing_speech(consumed: list[Any], plan, min_gap_s: float = MIN_GAP_S
                   ) -> list[tuple[float, float]]:
    """Passages parlés (carte de parole) qu'aucune phrase ne couvre."""

    if not plan:
        return []
    regions, smap = plan
    covered = sorted((float(getattr(s, "start", 0.0) or 0.0),
                      float(getattr(s, "end", 0.0) or 0.0)) for s in consumed)
    gaps: list[tuple[float, float]] = []
    for region_start, region_end in regions:
        cursor = float(region_start)
        for start, end in covered:
            if end <= cursor or start >= region_end:
                continue
            if start - cursor >= min_gap_s:
                gaps.append((cursor, start))
            cursor = max(cursor, end)
        if region_end - cursor >= min_gap_s:
            gaps.append((cursor, float(region_end)))
    return [(a, b) for a, b in gaps if smap.speech_at(a, b) >= 0.3]


def _unsupported(segment: Any, plan) -> bool:
    """Phrase posée sur un passage où personne ne parle (ni chant) d'après YAMNet,
    et dont Whisper lui-même doute : inventée (V1.4.0)."""

    if not plan:
        return False
    smap = plan[1]
    start = float(getattr(segment, "start", 0.0) or 0.0)
    end = float(getattr(segment, "end", start) or start)
    no_speech = float(getattr(segment, "no_speech_prob", 0.0) or 0.0)
    return smap.speech_at(start, end) < 0.03 and no_speech > 0.4


def load_whisper_audio(path: str | Path) -> Any:
    """Son mono 16 kHz en float32, sans passer par PyAV (V0.13.3.2).

    Le mixage de transcription est un WAV PCM 16 bits : il est lu
    directement. Tout autre format passe par FFmpeg ; si rien ne marche,
    le chemin est rendu tel quel.
    """

    import wave

    import numpy as np

    path = Path(path)
    try:
        with wave.open(str(path), "rb") as reader:
            channels = reader.getnchannels()
            width = reader.getsampwidth()
            rate = reader.getframerate()
            if width == 2 and rate == WHISPER_SAMPLE_RATE:
                raw = reader.readframes(reader.getnframes())
                samples = np.frombuffer(raw, np.int16).astype(np.float32) / 32768.0
                if channels > 1:
                    samples = samples.reshape(-1, channels).mean(axis=1)
                diagnostic_log("transcription_audio_loaded", method="wave",
                               seconds=round(len(samples) / WHISPER_SAMPLE_RATE, 2))
                return np.ascontiguousarray(samples, dtype=np.float32)
    except (wave.Error, EOFError, OSError):
        pass
    import subprocess

    from cuvio.infrastructure.ffmpeg_tools import HIDDEN_PROCESS_FLAGS, FFmpegTools

    ffmpeg = FFmpegTools.locate().ffmpeg
    result = None
    if ffmpeg:
        result = subprocess.run(
            [ffmpeg, "-hide_banner", "-loglevel", "error", "-i", str(path), "-vn",
             "-ac", "1", "-ar", str(WHISPER_SAMPLE_RATE), "-f", "f32le", "-"],
            capture_output=True, creationflags=HIDDEN_PROCESS_FLAGS,
        )
    if result is None or result.returncode != 0 or not result.stdout:
        # Dernier recours : faster-whisper lira le fichier lui-même.
        diagnostic_log("transcription_audio_load_failed", level="WARNING",
                       error=(result.stderr.decode("utf-8", "replace")[-200:]
                              if result is not None else "FFmpeg introuvable"))
        return path
    samples = np.frombuffer(result.stdout, np.float32).copy()
    diagnostic_log("transcription_audio_loaded", method="ffmpeg",
                   seconds=round(len(samples) / WHISPER_SAMPLE_RATE, 2))
    return samples
