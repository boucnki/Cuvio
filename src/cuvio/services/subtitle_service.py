from __future__ import annotations

import hashlib
import json
import re
from pathlib import Path

from cuvio.core.models import Project, SubtitleCue, normalized_subtitles


class SubtitleFormatError(ValueError):
    pass


_TIMECODE_PATTERN = re.compile(
    r"^(?P<hours>\d+):(?P<minutes>[0-5]\d):(?P<seconds>[0-5]\d)"
    r"[,.](?P<milliseconds>\d{1,3})$"
)


def parse_timecode(value: str) -> int:
    match = _TIMECODE_PATTERN.match(str(value).strip())
    if match is None:
        raise SubtitleFormatError(
            "Timecode invalide. Format attendu : 00:00:00,000."
        )
    milliseconds_text = match.group("milliseconds").ljust(3, "0")
    total_ms = (
        int(match.group("hours")) * 3_600_000
        + int(match.group("minutes")) * 60_000
        + int(match.group("seconds")) * 1_000
        + int(milliseconds_text)
    )
    return total_ms * 1_000


def format_timecode(value_us: int) -> str:
    total_ms = max(0, int(value_us)) // 1_000
    hours, remainder = divmod(total_ms, 3_600_000)
    minutes, remainder = divmod(remainder, 60_000)
    seconds, milliseconds = divmod(remainder, 1_000)
    return f"{hours:02d}:{minutes:02d}:{seconds:02d},{milliseconds:03d}"


_MARKUP = re.compile(r"<[^>]*>|\{\\[^}]*\}")
_ENTITIES = {"&amp;": "&", "&lt;": "<", "&gt;": ">", "&nbsp;": " ", "&lrm;": "", "&rlm;": ""}


def _clean_cue_text(text: str) -> str:
    """Remove <i>/<b>/<font>, WebVTT <c.x>/<v Nom>/<00:01.000> and {\\an8}."""

    value = _MARKUP.sub("", str(text))
    for entity, replacement in _ENTITIES.items():
        value = value.replace(entity, replacement)
    lines = [" ".join(line.split()) for line in value.split("\n")]
    return "\n".join(line for line in lines if line)


def _normalized_source(contents: str) -> str:
    return str(contents).lstrip("\ufeff").replace("\r\n", "\n").replace("\r", "\n")


def parse_srt(contents: str) -> list[SubtitleCue]:
    """Tolerant SubRip reader (V0.4.8.5).

    Accepts ``,`` or ``.`` milliseconds, missing numbers, HTML/ASS tags,
    junk lines and cue settings.  A broken block is skipped instead of
    refusing the whole file; only a file without any valid cue is refused.
    """

    source = _normalized_source(contents)
    lines = source.split("\n")
    cues: list[SubtitleCue] = []
    skipped = 0
    index = 0
    while index < len(lines):
        line = lines[index].strip()
        if "-->" not in line:
            index += 1
            continue
        try:
            start_text, end_text = (part.strip() for part in line.split("-->", 1))
            start_us = parse_timecode(start_text)
            end_us = parse_timecode(end_text.split()[0])
        except (SubtitleFormatError, IndexError):
            skipped += 1
            index += 1
            continue
        index += 1
        text_lines: list[str] = []
        while index < len(lines):
            current = lines[index]
            following = lines[index + 1] if index + 1 < len(lines) else ""
            if "-->" in current or not current.strip():
                break  # a blank line ends the caption (SubRip rule)
            if current.strip().isdigit() and "-->" in following:
                break
            text_lines.append(current)
            index += 1
        text = _clean_cue_text("\n".join(text_lines).strip())
        if not text or end_us <= start_us:
            skipped += 1
            continue
        cues.append(SubtitleCue(start_us=start_us, end_us=end_us, text=text))
    if not cues and source.strip():
        raise SubtitleFormatError("Aucun sous-titre valide dans ce fichier SRT.")
    return normalized_subtitles(cues)


_VTT_TIME = re.compile(
    r"^(?:(?P<hours>\d+):)?(?P<minutes>[0-5]?\d):(?P<seconds>[0-5]\d)[.,](?P<ms>\d{1,3})$"
)


def parse_vtt_timecode(value: str) -> int:
    match = _VTT_TIME.match(str(value).strip())
    if match is None:
        raise SubtitleFormatError("Timecode WebVTT invalide.")
    return (
        int(match.group("hours") or 0) * 3_600_000
        + int(match.group("minutes")) * 60_000
        + int(match.group("seconds")) * 1_000
        + int(match.group("ms").ljust(3, "0"))
    ) * 1_000


def parse_vtt(contents: str) -> list[SubtitleCue]:
    """WebVTT reader: NOTE/STYLE/REGION blocks, cue ids and settings ignored."""

    source = _normalized_source(contents)
    if not source.lstrip().startswith("WEBVTT"):
        raise SubtitleFormatError("Ce fichier n’est pas un WebVTT (en-tête WEBVTT absent).")
    blocks = re.split(r"\n\s*\n", source.strip())
    cues: list[SubtitleCue] = []
    for block in blocks[1:]:
        lines = block.split("\n")
        if not lines or lines[0].startswith(("NOTE", "STYLE", "REGION")):
            continue
        timing_index = next((i for i, line in enumerate(lines) if "-->" in line), None)
        if timing_index is None:
            continue
        start_text, rest = (part.strip() for part in lines[timing_index].split("-->", 1))
        try:
            start_us = parse_vtt_timecode(start_text)
            end_us = parse_vtt_timecode(rest.split()[0])
        except (SubtitleFormatError, IndexError):
            continue
        text = _clean_cue_text("\n".join(lines[timing_index + 1:]).strip())
        if text and end_us > start_us:
            cues.append(SubtitleCue(start_us=start_us, end_us=end_us, text=text))
    if not cues and len(blocks) > 1:
        raise SubtitleFormatError("Aucun sous-titre valide dans ce fichier WebVTT.")
    return normalized_subtitles(cues)


def format_vtt_timecode(value_us: int) -> str:
    return format_timecode(value_us).replace(",", ".")


def _single_line(text: str) -> str:
    """Une ligne par sous-titre dans les fichiers (V0.13.4).

    Les retours à la ligne de Cuvio servent à l'incrustation ; dans un
    .srt, Premiere, YouTube ou Aegisub (où ils s'affichent « \\N ») coupent
    eux-mêmes selon leur largeur.
    """

    return " ".join(str(text).split())


def serialize_vtt(cues: list[SubtitleCue]) -> str:
    from cuvio.engines.subtitle_render import caption_display_text

    blocks = ["WEBVTT"]
    for cue in normalized_subtitles(cues):
        text = _single_line(caption_display_text(cue.text))
        text = text.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")
        blocks.append(
            f"{format_vtt_timecode(cue.start_us)} --> "
            f"{format_vtt_timecode(cue.end_us)}\n{text}"
        )
    return "\n\n".join(blocks) + "\n"


def _read_text(source: Path) -> str:
    try:
        return source.read_text(encoding="utf-8-sig")
    except UnicodeDecodeError:
        return source.read_text(encoding="cp1252")


def load_subtitles(path: str | Path) -> list[SubtitleCue]:
    """SRT or WebVTT, chosen by extension or by the WEBVTT header."""

    source = Path(path).expanduser().resolve()
    try:
        contents = _read_text(source)
    except (OSError, UnicodeDecodeError) as exc:
        raise SubtitleFormatError(f"Impossible de lire le fichier : {exc}") from exc
    if source.suffix.lower() == ".vtt" or _normalized_source(contents).lstrip().startswith("WEBVTT"):
        return parse_vtt(contents)
    return parse_srt(contents)


def save_subtitles(path: str | Path, cues: list[SubtitleCue]) -> Path:
    destination = Path(path).expanduser().resolve()
    if destination.suffix.lower() == ".vtt":
        try:
            destination.parent.mkdir(parents=True, exist_ok=True)
            destination.write_text(serialize_vtt(cues), encoding="utf-8", newline="\n")
        except OSError as exc:
            raise SubtitleFormatError(f"Impossible d’enregistrer le WebVTT : {exc}") from exc
        return destination
    return save_srt(destination, cues)


def serialize_srt(cues: list[SubtitleCue]) -> str:
    # « *mot* » marks the emphasised word inside Cuvio only.
    from cuvio.engines.subtitle_render import caption_display_text

    blocks = []
    for index, cue in enumerate(normalized_subtitles(cues), start=1):
        blocks.append(
            f"{index}\n{format_timecode(cue.start_us)} --> "
            f"{format_timecode(cue.end_us)}\n{_single_line(caption_display_text(cue.text))}"
        )
    return "\n\n".join(blocks) + ("\n" if blocks else "")


def load_srt(path: str | Path) -> list[SubtitleCue]:
    source = Path(path).expanduser().resolve()
    try:
        return parse_srt(source.read_text(encoding="utf-8-sig"))
    except OSError as exc:
        raise SubtitleFormatError(f"Impossible de lire le SRT : {exc}") from exc
    except UnicodeDecodeError:
        try:
            return parse_srt(source.read_text(encoding="cp1252"))
        except (OSError, UnicodeDecodeError) as exc:
            raise SubtitleFormatError(f"Encodage SRT non pris en charge : {exc}") from exc


def save_srt(path: str | Path, cues: list[SubtitleCue]) -> Path:
    destination = Path(path).expanduser().resolve()
    if destination.suffix.lower() != ".srt":
        destination = destination.with_suffix(".srt")
    try:
        destination.parent.mkdir(parents=True, exist_ok=True)
        destination.write_text(serialize_srt(cues), encoding="utf-8-sig", newline="\n")
    except OSError as exc:
        raise SubtitleFormatError(f"Impossible d’enregistrer le SRT : {exc}") from exc
    return destination


def timeline_audio_signature(project: Project) -> str:
    """Fingerprint the timeline properties that affect transcription timing/audio."""

    payload = {
        "duration_us": project.timeline.duration_us,
        "clips": [
            {
                "id": clip.id,
                "media_id": clip.media_id,
                "timeline_start_us": clip.timeline_start_us,
                "source_in_us": clip.source_in_us,
                "source_out_us": clip.source_out_us,
                "track": clip.track,
                "volume_db": clip.volume_db,
                "muted": clip.muted,
                "audio_fade_in_us": clip.audio_fade_in_us,
                "audio_fade_out_us": clip.audio_fade_out_us,
                "voice_enhancement_enabled": clip.voice_enhancement_enabled,
            }
            for clip in project.timeline.sorted_clips()
            if project.media.get(clip.media_id)
            and project.media[clip.media_id].has_audio
        ],
        "track_states": {
            str(track): project.timeline.track_state(track).to_dict()
            for track in project.timeline.active_track_ids
        },
    }
    encoded = json.dumps(payload, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(encoded.encode("utf-8")).hexdigest()


__all__ = [
    "SubtitleFormatError",
    "format_timecode",
    "load_srt",
    "load_subtitles",
    "parse_vtt",
    "save_subtitles",
    "serialize_vtt",
    "parse_srt",
    "parse_timecode",
    "save_srt",
    "serialize_srt",
    "timeline_audio_signature",
]
