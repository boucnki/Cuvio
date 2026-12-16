"""V0.23 : échange de montages avec Premiere Pro et DaVinci Resolve.

- **Export** : XML « Final Cut Pro 7 » (xmeml), le format que Premiere Pro
  (Fichier > Importer) et DaVinci Resolve (Fichier > Importer > Timeline)
  lisent tous les deux. Plans vidéo et leur son, pistes audio, vitesse,
  volume, échelle / position / rotation, fondus enchaînés, marqueurs.
- **Import** : le même XML (Premiere : Fichier > Exporter > Final Cut Pro XML ;
  Resolve : Fichier > Exporter > Timeline > « FCP 7 XML »), le FCPXML que
  Resolve exporte par défaut (.fcpxml), et (V0.23.1) le projet Premiere
  lui-même (.prproj : plans, sons, pistes, vitesses ; pas les effets).

Ce qui ne passe pas d'un logiciel à l'autre (comme entre Premiere et Resolve) :
titres, effets, étalonnage, transitions autres qu'un fondu (exportées en
fondu enchaîné). Les médias restent à leur place : seul le montage voyage.

Échelle : Cuvio dit « 100 % = l'image tient dans le cadre » ; Premiere dit
« 100 % = taille réelle des pixels » ; Resolve recadre lui-même les médias
dans la timeline (100 % = adapté au cadre). L'export choisit selon le logiciel
visé, l'import selon le logiciel qui a écrit le fichier.
"""

from __future__ import annotations

import re
import uuid
import xml.etree.ElementTree as ET
from dataclasses import dataclass, field
from fractions import Fraction
from pathlib import Path
from urllib.parse import quote, unquote

from cuvio.core.models.timeline import AUDIO_TRACK_FIRST, MAX_AUDIO_TRACKS, MAX_VIDEO_TRACKS, video_track_id

TARGETS = ("premiere", "resolve")


# -- temps -------------------------------------------------------------------------------------


def xml_rate(num: int, den: int) -> tuple[int, bool]:
    """(timebase, ntsc) : 30000/1001 → (30, True)."""

    num, den = max(1, int(num)), max(1, int(den))
    if den == 1001:
        return max(1, round(num / 1000)), True
    return max(1, round(num / den)), False


def rate_fraction(timebase: int, ntsc: bool) -> tuple[int, int]:
    timebase = max(1, int(timebase))
    return (timebase * 1000, 1001) if ntsc else (timebase, 1)


def us_to_frames(us: int, num: int, den: int) -> int:
    return int(round(int(us) * num / (den * 1_000_000)))


def frames_to_us(frames: float, num: int, den: int) -> int:
    return int(round(float(frames) * den * 1_000_000 / max(1, num)))


def path_to_url(path: str) -> str:
    normalized = str(path).replace("\\", "/")
    if re.match(r"^[A-Za-z]:/", normalized):
        return "file://localhost/" + quote(normalized, safe="/:")
    return "file://localhost" + quote(normalized, safe="/:")


def url_to_path(url: str) -> str:
    text = unquote(str(url or "").strip())
    for prefix in ("file://localhost", "file://"):
        if text.lower().startswith(prefix):
            text = text[len(prefix):]
            break
    if re.match(r"^/[A-Za-z]:/", text):          # /C:/… (Windows)
        text = text[1:]
    if re.match(r"^[A-Za-z]:/", text):
        return text.replace("/", "\\") if "\\" in str(Path("a/b")) else text
    return text


# -- export xmeml -----------------------------------------------------------------------------


def _sub(parent, tag, text=None, **attrs):
    element = ET.SubElement(parent, tag, {k: str(v) for k, v in attrs.items()})
    if text is not None:
        element.text = str(text)
    return element


def _rate(parent, num, den):
    timebase, ntsc = xml_rate(num, den)
    rate = _sub(parent, "rate")
    _sub(rate, "timebase", timebase)
    _sub(rate, "ntsc", "TRUE" if ntsc else "FALSE")
    return rate


def _param(effect, pid, name, value, vmin=None, vmax=None):
    parameter = _sub(effect, "parameter", authoringApp="PremierePro")
    _sub(parameter, "parameterid", pid)
    _sub(parameter, "name", name)
    if vmin is not None:
        _sub(parameter, "valuemin", vmin)
        _sub(parameter, "valuemax", vmax)
    if isinstance(value, tuple):
        holder = _sub(parameter, "value")
        _sub(holder, "horiz", f"{value[0]:.6f}")
        _sub(holder, "vert", f"{value[1]:.6f}")
    else:
        _sub(parameter, "value", value)
    return parameter


def _effect(parent, name, effectid, category, kind, mediatype):
    filt = _sub(parent, "filter")
    effect = _sub(filt, "effect")
    _sub(effect, "name", name)
    _sub(effect, "effectid", effectid)
    _sub(effect, "effectcategory", category)
    _sub(effect, "effecttype", kind)
    _sub(effect, "mediatype", mediatype)
    return effect


def _fit_factor(media, width, height) -> float:
    if not media or media.width <= 0 or media.height <= 0:
        return 1.0
    return min(width / media.width, height / media.height)


@dataclass
class ExportReport:
    clips: int = 0
    audio: int = 0
    transitions: int = 0
    markers: int = 0
    skipped: list[str] = field(default_factory=list)


def export_xmeml(project, path: str | Path, *, target: str = "premiere",
                 name: str | None = None) -> ExportReport:
    """Écrit la séquence ouverte en XML FCP 7 (Premiere Pro / DaVinci Resolve)."""

    settings = project.settings
    num, den = int(settings.fps_numerator), int(settings.fps_denominator)
    width, height = int(settings.width), int(settings.height)
    timeline = project.timeline
    report = ExportReport()
    seq_name = name or getattr(getattr(project, "active_sequence", None), "name", None) or "Cuvio"

    root = ET.Element("xmeml", version="4")
    root.append(ET.Comment(f" Cuvio : export pour {target} "))
    sequence = _sub(root, "sequence", id="sequence-1")
    _sub(sequence, "uuid", str(uuid.uuid4()))
    _sub(sequence, "name", seq_name)
    _sub(sequence, "duration", us_to_frames(timeline.duration_us, num, den))
    _rate(sequence, num, den)
    timecode = _sub(sequence, "timecode")
    _rate(timecode, num, den)
    _sub(timecode, "string", "00:00:00:00")
    _sub(timecode, "frame", 0)
    _sub(timecode, "displayformat", "NDF")
    media_el = _sub(sequence, "media")
    video = _sub(media_el, "video")
    fmt = _sub(video, "format")
    chars = _sub(fmt, "samplecharacteristics")
    _rate(chars, num, den)
    _sub(chars, "width", width)
    _sub(chars, "height", height)
    _sub(chars, "anamorphic", "FALSE")
    _sub(chars, "pixelaspectratio", "square")
    _sub(chars, "fielddominance", "none")

    files_done: set[str] = set()
    counter = {"clip": 0}

    def file_element(parent, media):
        file_id = f"file-{media.id[:8]}"
        if file_id in files_done:
            _sub(parent, "file", id=file_id)
            return
        files_done.add(file_id)
        element = _sub(parent, "file", id=file_id)
        _sub(element, "name", media.filename)
        _sub(element, "pathurl", path_to_url(media.source_path))
        _rate(element, num, den)
        _sub(element, "duration", us_to_frames(media.duration_us, num, den))
        media_node = _sub(element, "media")
        if media.has_video:
            mv = _sub(media_node, "video")
            sc = _sub(mv, "samplecharacteristics")
            if media.fps_numerator:
                _rate(sc, media.fps_numerator, media.fps_denominator or 1)
            _sub(sc, "width", media.width)
            _sub(sc, "height", media.height)
        if media.has_audio:
            ma = _sub(media_node, "audio")
            sc = _sub(ma, "samplecharacteristics")
            _sub(sc, "depth", 16)
            _sub(sc, "samplerate", int(settings.audio_sample_rate))
            _sub(ma, "channelcount", 2)

    def clip_item(track_el, clip, media, kind, *, audio_index=1):
        counter["clip"] += 1
        item_id = f"clipitem-{counter['clip']}"
        item = _sub(track_el, "clipitem", id=item_id)
        _sub(item, "masterclipid", f"masterclip-{media.id[:8]}")
        _sub(item, "name", media.filename)
        _sub(item, "enabled", "TRUE")
        _sub(item, "duration", us_to_frames(media.duration_us, num, den))
        _rate(item, num, den)
        start = us_to_frames(clip.timeline_start_us, num, den)
        end = us_to_frames(clip.timeline_end_us, num, den)
        _sub(item, "start", start)
        _sub(item, "end", max(start + 1, end))
        source_in = us_to_frames(clip.source_in_us, num, den)
        source_out = us_to_frames(clip.source_out_us, num, den)
        _sub(item, "in", source_in)
        _sub(item, "out", max(source_in + 1, source_out))
        file_element(item, media)
        if kind == "audio":
            src = _sub(item, "sourcetrack")
            _sub(src, "mediatype", "audio")
            _sub(src, "trackindex", audio_index)
        speed = float(clip.speed_percent or 100.0)
        if abs(speed - 100.0) > 0.01:
            effect = _effect(item, "Time Remap", "timeremap", "motion", "motion", kind)
            _param(effect, "variablespeed", "variablespeed", 0, 0, 1)
            _param(effect, "speed", "speed", f"{speed:.4f}", -100000, 100000)
            _param(effect, "reverse", "reverse", "FALSE")
            _param(effect, "frameblending", "frameblending", "FALSE")
        if kind == "video":
            fit = _fit_factor(media, width, height) if target == "premiere" else 1.0
            scale = float(clip.scale_percent) * fit
            rotation = float(getattr(clip, "rotation_degrees", 0.0) or 0.0)
            px, py = float(clip.position_x), float(clip.position_y)
            if abs(scale - 100.0) > 0.01 or rotation or px or py:
                effect = _effect(item, "Basic Motion", "basic", "motion", "motion", "video")
                _param(effect, "scale", "Scale", f"{scale:.4f}", 0, 1000)
                _param(effect, "rotation", "Rotation", f"{rotation:.4f}", -8640, 8640)
                _param(effect, "center", "Center", (px / max(1, width), py / max(1, height)))
            opacity = float(getattr(clip, "opacity_percent", 100.0) or 100.0)
            if opacity < 99.99:
                effect = _effect(item, "Opacity", "opacity", "motion", "motion", "video")
                _param(effect, "opacity", "opacity", f"{opacity:.2f}", 0, 100)
        else:
            gain = 10 ** (float(clip.volume_db or 0.0) / 20.0)
            if abs(gain - 1.0) > 0.001:
                effect = _effect(item, "Audio Levels", "audiolevels", "audiolevels",
                                 "audiolevels", "audio")
                _param(effect, "level", "Level", f"{gain:.5f}", 0, 3.98109)
        return item

    # vidéo : une piste xmeml par piste Cuvio (V1 en bas)
    ordered_video = [video_track_id(n) for n in range(1, timeline.video_track_count + 1)]
    embedded_audio: dict[int, list] = {}
    for number, track in enumerate(ordered_video, 1):
        track_el = _sub(video, "track")
        clips = sorted((c for c in timeline.clips if c.track == track),
                       key=lambda c: c.timeline_start_us)
        by_id = {c.id: c for c in clips}
        transitions = {t.outgoing_clip_id: t for t in timeline.transitions
                       if t.outgoing_clip_id in by_id}
        for clip in clips:
            media = project.media.get(clip.media_id)
            if media is None:
                continue
            clip_item(track_el, clip, media, "video")
            report.clips += 1
            if media.has_audio and not clip.muted and not media.is_image:
                embedded_audio.setdefault(number, []).append((clip, media))
            transition = transitions.get(clip.id)
            if transition is not None:
                incoming = by_id.get(transition.incoming_clip_id)
                if incoming is not None:
                    cut = clip.timeline_end_us
                    half = int(transition.duration_us) // 2
                    item = _sub(track_el, "transitionitem")
                    _rate(item, num, den)
                    _sub(item, "start", us_to_frames(cut - half, num, den))
                    _sub(item, "end", us_to_frames(cut + half, num, den))
                    _sub(item, "alignment", "center")
                    effect = _sub(item, "effect")
                    _sub(effect, "name", "Cross Dissolve")
                    _sub(effect, "effectid", "Cross Dissolve")
                    _sub(effect, "effectcategory", "Dissolve")
                    _sub(effect, "effecttype", "transition")
                    _sub(effect, "mediatype", "video")
                    report.transitions += 1
        _sub(track_el, "enabled", "TRUE")
        _sub(track_el, "locked", "FALSE")

    audio = _sub(media_el, "audio")
    _sub(audio, "numOutputChannels", 2)
    afmt = _sub(audio, "format")
    asc = _sub(afmt, "samplecharacteristics")
    _sub(asc, "depth", 16)
    _sub(asc, "samplerate", int(settings.audio_sample_rate))
    for number in sorted(embedded_audio):
        track_el = _sub(audio, "track")
        for clip, media in embedded_audio[number]:
            clip_item(track_el, clip, media, "audio")
            report.audio += 1
    for index in range(timeline.audio_track_count):
        track = AUDIO_TRACK_FIRST + index
        clips = sorted((c for c in timeline.clips if c.track == track),
                       key=lambda c: c.timeline_start_us)
        if not clips:
            continue
        track_el = _sub(audio, "track")
        for clip in clips:
            media = project.media.get(clip.media_id)
            if media is None or not media.has_audio:
                continue
            clip_item(track_el, clip, media, "audio")
            report.audio += 1
    for marker in sorted(getattr(project, "markers", []) or [], key=lambda m: m.time_us):
        element = _sub(sequence, "marker")
        _sub(element, "name", marker.name or "Marqueur")
        _sub(element, "comment", "")
        frame = us_to_frames(marker.time_us, num, den)
        _sub(element, "in", frame)
        _sub(element, "out", -1)
        report.markers += 1
    if timeline.title_clips:
        report.skipped.append(f"{len(timeline.title_clips)} titre(s) (à refaire dans l'autre logiciel)")
    others = [t for t in timeline.transitions if t.kind not in ("crossfade", "soft_dissolve")]
    if others:
        report.skipped.append(f"{len(others)} transition(s) exportée(s) en fondu enchaîné")
    ET.indent(root, space="  ")
    data = ET.tostring(root, encoding="unicode")
    Path(path).write_text('<?xml version="1.0" encoding="UTF-8"?>\n<!DOCTYPE xmeml>\n' + data,
                          encoding="utf-8")
    return report


# -- lecture (xmeml et fcpxml) ----------------------------------------------------------------


@dataclass
class ImportedClip:
    path: str
    kind: str                 # "video" | "audio"
    track: int                # 1, 2… dans sa catégorie
    start_us: int
    end_us: int
    in_us: int
    out_us: int
    speed: float = 100.0
    scale: float | None = None          # échelle du fichier (convention du logiciel)
    center: tuple[float, float] = (0.0, 0.0)
    rotation: float = 0.0
    volume_db: float = 0.0
    enabled: bool = True
    link: str = ""            # identifiant de liaison image / son
    name: str = ""
    fit_frame: bool = False   # V0.23.1 : « adapter au cadre » (projet Premiere)


@dataclass
class ImportedTimeline:
    name: str
    width: int
    height: int
    fps: tuple[int, int]
    clips: list[ImportedClip] = field(default_factory=list)
    transitions: list[tuple[int, int, int]] = field(default_factory=list)   # (piste, début, fin)
    markers: list[tuple[int, str]] = field(default_factory=list)
    source_app: str = "premiere"
    # chemin → {duration_us, width, height, fps, has_video, has_audio} (média manquant)
    files: dict[str, dict] = field(default_factory=dict)


class InterchangeError(ValueError):
    pass


def _text(node, path, default=None):
    found = node.find(path) if node is not None else None
    return found.text.strip() if found is not None and found.text else default


def _int(node, path, default=0):
    try:
        return int(float(_text(node, path, default)))
    except (TypeError, ValueError):
        return default


def _node_rate(node, fallback):
    rate = node.find("rate") if node is not None else None
    if rate is None:
        return fallback
    timebase = _int(rate, "timebase", 0)
    if not timebase:
        return fallback
    return rate_fraction(timebase, (_text(rate, "ntsc", "FALSE") or "").upper() == "TRUE")


def read_timeline(path: str | Path, sequence: str | None = None) -> ImportedTimeline:
    """Montage d'un XML (xmeml / fcpxml) ou d'un projet Premiere (.prproj). Pour un
    .prproj, ``sequence`` choisit la séquence (sinon celle qui a le plus de plans)."""

    suffix = Path(path).suffix.lower()
    if suffix == ".prproj":
        found = read_prproj(path)
        if sequence:
            for item in found:
                if item.name == sequence:
                    return item
        return max(found, key=lambda t: len(t.clips))
    if suffix == ".drp":
        raise InterchangeError(
            "Un projet DaVinci Resolve (.drp) est un format fermé. Dans Resolve : clic droit sur "
            "la timeline > Timelines > Exporter > « FCP 7 XML » (ou Fichier > Exporter > "
            "Timeline), puis importe ce fichier XML dans Cuvio.")
    text = Path(path).read_text(encoding="utf-8", errors="replace")
    try:
        root = ET.fromstring(re.sub(r"<!DOCTYPE[^>]*>", "", text, count=1))
    except ET.ParseError as exc:
        raise InterchangeError(f"Fichier XML illisible : {exc}") from exc
    if root.tag == "xmeml":
        return _read_xmeml(root, text)
    if root.tag == "fcpxml":
        return _read_fcpxml(root)
    raise InterchangeError("Ce fichier n'est pas un montage XML de Premiere, DaVinci Resolve "
                           "ou Final Cut (xmeml / fcpxml).")


def _source_app(text: str) -> str:
    if "Cuvio : export pour resolve" in text:
        return "resolve"
    if "Cuvio : export pour premiere" in text or "PremierePro" in text:
        return "premiere"
    if "DaVinci" in text or "Resolve" in text:
        return "resolve"
    return "premiere"


def _read_xmeml(root, text: str) -> ImportedTimeline:
    sequence = root.find(".//sequence")
    if sequence is None:
        raise InterchangeError("Aucune séquence dans ce fichier XML.")
    fps = _node_rate(sequence, (25, 1))
    chars = sequence.find("media/video/format/samplecharacteristics")
    result = ImportedTimeline(
        name=_text(sequence, "name", "Séquence importée") or "Séquence importée",
        width=_int(chars, "width", 1920) or 1920, height=_int(chars, "height", 1080) or 1080,
        fps=fps, source_app=_source_app(text))
    files: dict[str, str] = {}
    for element in root.iter("file"):
        url = _text(element, "pathurl")
        if element.get("id") and url:
            path = url_to_path(url)
            files[element.get("id")] = path
            num, den = _node_rate(element, fps)
            sc = element.find("media/video/samplecharacteristics")
            result.files[path] = {
                "duration_us": frames_to_us(_int(element, "duration", 0), num, den),
                "width": _int(sc, "width", 0), "height": _int(sc, "height", 0),
                "fps": _node_rate(sc, (num, den)) if sc is not None else (num, den),
                "has_video": element.find("media/video") is not None,
                "has_audio": element.find("media/audio") is not None,
            }
    for kind in ("video", "audio"):
        tracks = sequence.findall(f"media/{kind}/track")
        for number, track in enumerate(tracks, 1):
            items = list(track)
            for index, item in enumerate(items):
                if item.tag == "transitionitem" and kind == "video":
                    num, den = _node_rate(item, fps)
                    start = frames_to_us(_int(item, "start"), num, den)
                    end = frames_to_us(_int(item, "end"), num, den)
                    if end > start:
                        result.transitions.append((number, start, end))
                    continue
                if item.tag != "clipitem":
                    continue
                file_el = item.find("file")
                path = files.get(file_el.get("id")) if file_el is not None else None
                if not path:
                    continue
                num, den = _node_rate(item, fps)
                start = _int(item, "start", -1)
                end = _int(item, "end", -1)
                src_in = _int(item, "in", 0)
                src_out = _int(item, "out", 0)
                if src_out <= src_in:
                    continue
                speed = 100.0
                scale, center, rotation, volume = None, (0.0, 0.0), 0.0, 0.0
                for effect in item.iter("effect"):
                    effect_id = (_text(effect, "effectid", "") or "").lower()
                    params = {(_text(p, "parameterid", "") or "").lower(): p
                              for p in effect.findall("parameter")}
                    if effect_id == "timeremap" and "speed" in params:
                        try:
                            speed = abs(float(_text(params["speed"], "value", "100")))
                        except ValueError:
                            pass
                    elif effect_id == "basic":
                        if "scale" in params:
                            try:
                                scale = float(_text(params["scale"], "value", "100"))
                            except ValueError:
                                scale = None
                        if "rotation" in params:
                            try:
                                rotation = float(_text(params["rotation"], "value", "0"))
                            except ValueError:
                                pass
                        if "center" in params:
                            value = params["center"].find("value")
                            try:
                                center = (float(_text(value, "horiz", "0")),
                                          float(_text(value, "vert", "0")))
                            except ValueError:
                                pass
                    elif effect_id == "audiolevels" and "level" in params:
                        try:
                            gain = float(_text(params["level"], "value", "1"))
                            if gain > 0:
                                from math import log10

                                volume = 20 * log10(gain)
                        except ValueError:
                            pass
                if speed <= 0:
                    speed = 100.0
                length = round((src_out - src_in) * 100.0 / speed)
                if start < 0 and end >= 0:
                    start = end - length
                elif end < 0 and start >= 0:
                    end = start + length
                elif start < 0 and end < 0:
                    continue
                if abs((end - start) - (src_out - src_in)) > 1 and abs(speed - 100) < 0.01:
                    speed = (src_out - src_in) * 100.0 / max(1, end - start)
                link = ""
                for link_el in item.findall("link"):
                    ref = _text(link_el, "linkclipref")
                    if ref:
                        link += ref + ","
                result.clips.append(ImportedClip(
                    path=path, kind=kind, track=number,
                    start_us=frames_to_us(start, num, den), end_us=frames_to_us(end, num, den),
                    in_us=frames_to_us(src_in, num, den), out_us=frames_to_us(src_out, num, den),
                    speed=speed, scale=scale, center=center, rotation=rotation,
                    volume_db=volume, enabled=(_text(item, "enabled", "TRUE") or "").upper() != "FALSE",
                    link=link + (item.get("id") or ""), name=_text(item, "name", "") or ""))
    for marker in sequence.findall("marker"):
        frame = _int(marker, "in", -1)
        if frame >= 0:
            result.markers.append((frames_to_us(frame, *fps), _text(marker, "name", "") or ""))
    return result


# -- V0.23.1 : projet Premiere Pro (.prproj) --------------------------------------------------
#
# Un .prproj est un XML compressé (gzip) : des objets numérotés (ObjectID / ObjectUID)
# qui se citent (ObjectRef / ObjectURef). Séquence → groupes de pistes → pistes →
# éléments de piste (début / fin en « ticks ») → sous-plan → plan (entrée / sortie) →
# source → média (chemin du fichier). Les effets (échelle, position…) ne sont pas lus :
# les plans arrivent à leur taille d'origine, ou adaptés au cadre si Premiere le faisait.

PR_TICKS = 254_016_000_000
PR_VIDEO = "228cda18-3625-4d2d-951e-348879e4ed93"
PR_AUDIO = "80b8e3d5-6dca-4195-aefb-cb5f407ab009"


def _pr_fps(ticks_per_frame: int, fallback=(25, 1)) -> tuple[int, int]:
    if ticks_per_frame <= 0:
        return fallback
    value = PR_TICKS / ticks_per_frame
    for base in (24, 30, 48, 60, 120):
        if abs(value - base * 1000 / 1001) < 0.005:
            return base * 1000, 1001
    if abs(value - round(value)) < 0.01:
        return int(round(value)), 1
    frac = Fraction(PR_TICKS, ticks_per_frame).limit_denominator(1001)
    return frac.numerator, frac.denominator


def _pr_us(ticks: int) -> int:
    return int(round(ticks * 1_000_000 / PR_TICKS))


_PR_STOP = ("Sequence", "TrackGroup", "ClipTrack", "ClipTrackItem", "Transition", "Project",
            "BinProjectItem", "RootProjectItem")


def _pr_path(text: str | None) -> str:
    value = (text or "").strip()
    if value.startswith("\\\\?\\"):
        value = value[4:]
    return value


def read_prproj(path: str | Path) -> list[ImportedTimeline]:
    """Toutes les séquences non vides d'un projet Premiere Pro.

    V0.23.2 : lecture « par les liens » plutôt que par un chemin fixe dans le XML.
    Depuis chaque élément de piste, Cuvio suit les références (sous-plan → plan →
    source → média) jusqu'au fichier, quel que soit l'emboîtement exact, qui change
    d'une version de Premiere à l'autre. Si rien n'est trouvé, la structure du fichier
    (noms des balises, sans chemins) part dans le diagnostic."""

    import gzip
    from collections import Counter

    raw = Path(path).read_bytes()
    if raw[:2] == b"\x1f\x8b":
        try:
            raw = gzip.decompress(raw)
        except (OSError, EOFError) as exc:
            raise InterchangeError(f"Projet Premiere illisible : {exc}") from exc
    try:
        root = ET.fromstring(raw)
    except ET.ParseError as exc:
        raise InterchangeError(f"Projet Premiere illisible : {exc}") from exc
    if root.tag != "PremiereData":
        raise InterchangeError("Ce fichier n'est pas un projet Premiere Pro.")
    by_id: dict[str, ET.Element] = {}
    by_uid: dict[str, ET.Element] = {}
    for element in root.iter():
        if element.get("ObjectID"):
            by_id[element.get("ObjectID")] = element
        if element.get("ObjectUID"):
            by_uid[element.get("ObjectUID")] = element

    def target(element):
        if element.get("ObjectRef"):
            return by_id.get(element.get("ObjectRef"))
        if element.get("ObjectURef"):
            return by_uid.get(element.get("ObjectURef"))
        return None

    def links(obj, tag: str | None = None):
        """Objets cités dans ``obj`` (dans l'ordre), éventuellement par une balise ``tag``."""

        for element in obj.iter():
            if element is obj or (tag is not None and element.tag != tag):
                continue
            found = target(element)
            if found is not None and found is not obj:
                yield element, found

    def number(node, tag_path: str, default: int = 0) -> int:
        if node is None:
            return default
        text = _text(node, tag_path)
        if text in (None, ""):
            return default
        try:
            return int(float(text))
        except ValueError:
            return default

    def stream_info(media) -> dict:
        info: dict = {"has_video": False, "has_audio": False}
        for element, found in links(media):
            if "VideoStream" in element.tag or "VideoStream" in found.tag:
                info["has_video"] = True
                rect = (_text(found, "FrameRect") or "").split(",")
                if len(rect) == 4:
                    try:
                        info["width"], info["height"] = int(rect[2]), int(rect[3])
                    except ValueError:
                        pass
                info["fps"] = _pr_fps(number(found, "FrameRate"))
                info["duration_us"] = _pr_us(number(found, "Duration"))
            elif "AudioStream" in element.tag or "AudioStream" in found.tag:
                info["has_audio"] = True
                info.setdefault("duration_us", _pr_us(number(found, "Duration")))
        return info

    def follow(item) -> dict:
        """Du plan sur la piste jusqu'au fichier : entrée / sortie, vitesse, média."""

        found: dict = {}
        queue = [(item, 0)]
        seen = {id(item)}
        while queue and len(seen) < 400:
            obj, depth = queue.pop(0)
            tag = obj.tag
            if obj is not item:
                if "in" not in found and tag.endswith("Clip") and obj.find("Clip/InPoint") is not None:
                    found["in"] = number(obj, "Clip/InPoint")
                    found["out"] = number(obj, "Clip/OutPoint", -1)
                    found["speed"] = _text(obj, "Clip/PlaybackSpeed")
                    found["fit"] = number(obj, "ScaleToFramePolicy", 0) > 0
                if "name" not in found and tag == "SubClip" and _text(obj, "Name"):
                    found["name"] = _text(obj, "Name")
                if tag == "Media":
                    media_path = _pr_path(_text(obj, "ActualMediaFilePath")
                                          or _text(obj, "FilePath") or _text(obj, "RelativePath"))
                    if media_path:
                        found["path"] = media_path
                        found["info"] = stream_info(obj)
                        if "in" in found:
                            return found
                        continue
            if depth >= 8:
                continue
            for _element, linked in links(obj):
                if id(linked) in seen:
                    continue
                if linked.tag != "Media" and any(word in linked.tag for word in _PR_STOP):
                    continue
                seen.add(id(linked))
                queue.append((linked, depth + 1))
        return found

    counts = Counter(element.tag for element in list(by_id.values()) + list(by_uid.values()))
    report: list[dict] = []
    timelines: list[ImportedTimeline] = []
    for seq in root.iter("Sequence"):
        if not (seq.get("ObjectUID") or seq.get("ObjectID")):
            continue
        result = ImportedTimeline(name=_text(seq, "Name", "Séquence Premiere") or "Séquence Premiere",
                                  width=1920, height=1080, fps=(25, 1), source_app="premiere")
        stats = {"groups": 0, "tracks": 0, "items": 0, "no_media": 0, "no_time": 0}
        groups = []
        for group_el in seq.iter("TrackGroup"):
            second = group_el.find("Second")
            holder = target(second) if second is not None else None
            if holder is None:
                continue
            guid = (_text(group_el, "First") or "").strip().lower()
            kind = ("video" if "Video" in holder.tag or guid == PR_VIDEO else
                    "audio" if "Audio" in holder.tag or guid == PR_AUDIO else "")
            if kind:
                groups.append((kind, holder))
        stats["groups"] = len(groups)
        for kind, holder in groups:
            if kind == "video":
                result.fps = _pr_fps(number(holder, ".//FrameRate"), result.fps)
                rect = (_text(holder, "FrameRect") or _text(holder, ".//FrameRect") or "").split(",")
                if len(rect) == 4:
                    try:
                        result.width, result.height = int(rect[2]) or 1920, int(rect[3]) or 1080
                    except ValueError:
                        pass
            tracks = [found for _e, found in links(holder, "Track")]
            stats["tracks"] += len(tracks)
            for track_number, track in enumerate(tracks, 1):
                muted = (_text(track, ".//Track/IsMuted") or "").lower() == "true"
                for _element, item in links(track, "TrackItem"):
                    if "Transition" in item.tag:
                        continue
                    stats["items"] += 1
                    item_kind = ("audio" if item.tag.startswith("Audio") else
                                 "video" if item.tag.startswith("Video") else kind)
                    start = number(item, ".//TrackItem/Start", 0)
                    end = number(item, ".//TrackItem/End", -1)
                    if end <= start:
                        stats["no_time"] += 1
                        continue
                    chain = follow(item)
                    file_path = chain.get("path")
                    if not file_path:
                        stats["no_media"] += 1
                        continue
                    src_in = int(chain.get("in", 0))
                    src_out = int(chain.get("out", -1))
                    if src_out <= src_in:
                        src_out = src_in + (end - start)
                    speed = 100.0
                    try:
                        if chain.get("speed"):
                            speed = abs(float(chain["speed"])) * 100.0
                    except ValueError:
                        speed = 100.0
                    span = (src_out - src_in) * 100.0 / max(1, end - start)
                    if abs(span - speed) > 1.0:
                        speed = span
                    if speed <= 0:
                        speed = 100.0
                    result.files.setdefault(file_path, chain.get("info") or {})
                    result.clips.append(ImportedClip(
                        path=file_path, kind=item_kind, track=track_number,
                        start_us=_pr_us(start), end_us=_pr_us(end),
                        in_us=_pr_us(src_in), out_us=_pr_us(src_out), speed=speed,
                        enabled=not muted, fit_frame=bool(chain.get("fit")),
                        name=chain.get("name") or Path(file_path.replace("\\", "/")).name,
                        link=item.get("ObjectID") or ""))
        report.append(stats)
        if result.clips:
            timelines.append(result)
    if not timelines:
        try:
            from cuvio.services.diagnostic_service import diagnostic_log

            diagnostic_log("prproj_structure", level="WARNING", version=root.get("Version"),
                           sequences=report[:20], objects=dict(counts.most_common(80)))
        except Exception:  # noqa: BLE001 - le diagnostic ne doit rien bloquer
            pass
        items = sum(r["items"] for r in report)
        no_media = sum(r["no_media"] for r in report)
        detail = (f" ({len(report)} séquence(s), {items} élément(s) de piste"
                  + (f", dont {no_media} sans fichier : séquences imbriquées ?" if no_media else "")
                  + ")")
        raise InterchangeError("Aucune séquence avec des plans dans ce projet Premiere" + detail
                               + ". Dans Premiere : Fichier > Exporter > Final Cut Pro XML, "
                               "puis importe le .xml.")
    return timelines


def prproj_sequences(path: str | Path) -> list[tuple[str, int]]:
    """(nom, nombre de plans) de chaque séquence non vide d'un .prproj."""

    return [(t.name, len(t.clips)) for t in read_prproj(path)]


def _fcp_time(value: str | None) -> Fraction:
    """« 1001/30000s », « 5s », « 0s » → secondes."""

    if not value:
        return Fraction(0)
    value = value.strip().rstrip("s")
    try:
        return Fraction(value)
    except (ValueError, ZeroDivisionError):
        return Fraction(0)


def _read_fcpxml(root) -> ImportedTimeline:
    formats = {f.get("id"): f for f in root.iter("format")}
    assets = {}
    asset_files: dict[str, dict] = {}
    for asset in root.iter("asset"):
        src = asset.get("src")
        rep = asset.find("media-rep")
        if rep is not None and rep.get("src"):
            src = rep.get("src")
        if src:
            path = url_to_path(src)
            assets[asset.get("id")] = (path, asset.get("hasVideo", "1") != "0",
                                       asset.get("hasAudio", "0") == "1")
            asset_format = formats.get(asset.get("format"))
            asset_frame = (_fcp_time(asset_format.get("frameDuration"))
                           if asset_format is not None else Fraction(0))
            asset_files[path] = {
                "duration_us": int(round(_fcp_time(asset.get("duration")) * 1_000_000)),
                "width": int(asset_format.get("width", 0)) if asset_format is not None else 0,
                "height": int(asset_format.get("height", 0)) if asset_format is not None else 0,
                "fps": ((asset_frame.denominator, asset_frame.numerator) if asset_frame
                        else (25, 1)),
                "has_video": asset.get("hasVideo", "1") != "0",
                "has_audio": asset.get("hasAudio", "0") == "1",
            }
    sequence = root.find(".//sequence")
    if sequence is None:
        raise InterchangeError("Aucune séquence dans ce fichier FCPXML.")
    project = root.find(".//project")
    fmt = formats.get(sequence.get("format"))
    width = int(fmt.get("width", 1920)) if fmt is not None else 1920
    height = int(fmt.get("height", 1080)) if fmt is not None else 1080
    frame = _fcp_time(fmt.get("frameDuration")) if fmt is not None else Fraction(1, 25)
    fps = (frame.denominator, frame.numerator) if frame else (25, 1)
    result = ImportedTimeline(
        name=(project.get("name") if project is not None else None) or "Séquence importée",
        width=width, height=height, fps=fps, source_app="resolve", files=asset_files)
    spine = sequence.find("spine")
    if spine is None:
        return result

    def us(value: Fraction) -> int:
        return int(round(value * 1_000_000))

    def add(item, timeline_start: Fraction, lane: int):
        ref = item.get("ref")
        if item.tag == "clip":
            inner = item.find("video") or item.find("asset-clip") or item.find("audio")
            ref = inner.get("ref") if inner is not None else None
        if ref not in assets:
            return
        path, has_video, _has_audio = assets[ref]
        start = _fcp_time(item.get("start"))
        duration = _fcp_time(item.get("duration"))
        if duration <= 0:
            return
        kind = "audio" if (lane < 0 or not has_video or item.tag == "audio") else "video"
        speed = 100.0
        timemap = item.find("timeMap")
        if timemap is not None:
            points = timemap.findall("timept")
            if len(points) >= 2:
                t0, v0 = _fcp_time(points[0].get("time")), _fcp_time(points[0].get("value"))
                t1, v1 = _fcp_time(points[-1].get("time")), _fcp_time(points[-1].get("value"))
                if t1 > t0:
                    speed = float((v1 - v0) / (t1 - t0)) * 100
        scale, center, rotation = None, (0.0, 0.0), 0.0
        transform = item.find("adjust-transform")
        if transform is not None:
            try:
                scale = float((transform.get("scale") or "1 1").split()[0]) * 100
                px, py = (float(v) for v in (transform.get("position") or "0 0").split()[:2])
                # FCPXML : position en % de la hauteur de l'image, y vers le haut
                center = (px / 100.0 * height / max(1, width), -py / 100.0)
                rotation = float(transform.get("rotation") or 0)
            except ValueError:
                pass
        volume = 0.0
        adjust = item.find("adjust-volume")
        if adjust is not None and adjust.get("amount"):
            try:
                volume = float(adjust.get("amount").rstrip("dB"))
            except ValueError:
                pass
        source_length = duration * Fraction(speed / 100).limit_denominator(1000)
        result.clips.append(ImportedClip(
            path=path, kind=kind, track=(lane + 1 if kind == "video" else max(1, -lane)),
            start_us=us(timeline_start), end_us=us(timeline_start + duration),
            in_us=us(start), out_us=us(start + source_length), speed=speed, scale=scale,
            center=center, rotation=rotation, volume_db=volume,
            enabled=item.get("enabled", "1") != "0", name=item.get("name", "")))
        # plans liés (connectés) : leur « offset » est dans le temps du parent
        for child in item:
            if child.tag in ("asset-clip", "clip", "audio", "video") and child.get("lane"):
                child_start = timeline_start + (_fcp_time(child.get("offset")) - start)
                add(child, child_start, int(child.get("lane")))

    for item in spine:
        offset = _fcp_time(item.get("offset"))
        if item.tag in ("asset-clip", "clip", "video", "audio"):
            add(item, offset, 0)
        elif item.tag == "gap":
            for child in item:
                if child.get("lane"):
                    gap_start = _fcp_time(item.get("start"))
                    add(child, offset + (_fcp_time(child.get("offset")) - gap_start),
                        int(child.get("lane")))
        elif item.tag == "transition":
            duration = _fcp_time(item.get("duration"))
            result.transitions.append((1, us(offset), us(offset + duration)))
    for marker in sequence.iter("marker"):
        result.markers.append((us(_fcp_time(marker.get("start"))), marker.get("value", "")))
    return result


__all__ = ["TARGETS", "ExportReport", "ImportedClip", "ImportedTimeline", "InterchangeError",
           "export_xmeml", "read_timeline", "xml_rate", "rate_fraction", "path_to_url",
           "url_to_path", "us_to_frames", "frames_to_us", "MAX_VIDEO_TRACKS", "MAX_AUDIO_TRACKS"]


# -- import dans Cuvio ------------------------------------------------------------------------


def find_media_file(path: str, xml_path: str | Path) -> str | None:
    """Le fichier tel quel, sinon un fichier du même nom près du XML."""

    candidate = Path(path)
    if candidate.is_file():
        return str(candidate)
    name = Path(str(path).replace("\\", "/")).name
    if not name:
        return None
    folder = Path(xml_path).resolve().parent
    for base in (folder, folder.parent):
        direct = base / name
        if direct.is_file():
            return str(direct)
        try:
            for found in base.rglob(name):
                if found.is_file():
                    return str(found)
        except OSError:
            continue
    return None


def offline_asset(path: str, info: dict):
    """Média introuvable : gardé hors ligne (Fichier > Retrouver les médias)."""

    from cuvio.core.models.media import MediaAsset

    fps = info.get("fps") or (25, 1)
    suffix = Path(str(path).replace("\\", "/")).suffix.lower()
    kind = ("image" if suffix in (".png", ".jpg", ".jpeg", ".webp", ".bmp", ".tif", ".tiff")
            else "audio" if not info.get("has_video", True) else "video")
    return MediaAsset(
        id=str(uuid.uuid4()), source_path=str(path),
        filename=Path(str(path).replace("\\", "/")).name or "média",
        duration_us=max(1_000_000, int(info.get("duration_us") or 0)),
        width=int(info.get("width") or 0) or 1920, height=int(info.get("height") or 0) or 1080,
        fps_numerator=int(fps[0]), fps_denominator=int(fps[1]),
        has_audio=bool(info.get("has_audio", True)), has_video=kind != "audio",
        media_kind=kind)


def _cutdeck_speed(speed: float | None) -> float:
    """Vitesse que Cuvio sait rendre (25 à 800 %)."""

    from cuvio.core.models.clip import MAX_RENDER_SPEED_PERCENT

    return max(25.0, min(float(MAX_RENDER_SPEED_PERCENT), float(speed or 100.0)))


def _source_out(item: ImportedClip) -> int:
    """V0.23.2 : fin dans la source pour que le plan dure exactement (fin − début) sur
    la timeline, à la vitesse que Cuvio applique (25 à 800 %). Avant, les arrondis
    (ou une vitesse sous 25 %) faisaient déborder un plan sur le suivant."""

    speed = _cutdeck_speed(item.speed) / 100.0
    length = item.end_us - item.start_us
    if length <= 0:
        return max(item.in_us + 40_000, item.out_us)
    return max(0, item.in_us) + max(40_000, int(length * speed))


def build_timeline(project, imported: ImportedTimeline, media_by_path: dict[str, object]):
    """Remplit ``project.timeline`` (séquence neuve) ; renvoie (plans, notes)."""

    from cuvio.core.models.clip import TimelineClip
    from cuvio.core.models.marker import Marker

    timeline = project.timeline
    width, height = project.settings.width, project.settings.height
    notes: list[str] = []
    video_clips = [c for c in imported.clips if c.kind == "video"]
    audio_clips = [c for c in imported.clips if c.kind == "audio"]

    # son d'un plan vidéo (même fichier, même instant) : gardé dans le plan
    def same(a: ImportedClip, b: ImportedClip) -> bool:
        return (a.path == b.path and abs(a.start_us - b.start_us) < 60_000
                and abs(a.in_us - b.in_us) < 60_000)

    embedded: set[int] = set()
    voiced: dict[int, float] = {}
    for vi, vclip in enumerate(video_clips):
        for ai, aclip in enumerate(audio_clips):
            if ai not in embedded and same(vclip, aclip):
                embedded.add(ai)
                voiced.setdefault(vi, aclip.volume_db)
    # stéréo répartie sur deux pistes (L / R) : un seul son
    free_audio: list[ImportedClip] = []
    for ai, aclip in enumerate(audio_clips):
        if ai in embedded:
            continue
        if any(same(aclip, kept) for kept in free_audio):
            continue
        free_audio.append(aclip)

    placed = 0
    max_video = 1
    for vi, item in enumerate(video_clips):
        media = media_by_path.get(item.path)
        if media is None:
            continue
        number = min(MAX_VIDEO_TRACKS, max(1, item.track))
        if item.track > MAX_VIDEO_TRACKS and "pistes" not in " ".join(notes):
            notes.append(f"plus de {MAX_VIDEO_TRACKS} pistes vidéo : les dernières sont regroupées")
        max_video = max(max_video, number)
        fit = min(width / media.width, height / media.height) if media.width and media.height else 1.0
        # V0.23.2 (retour de Clément) : un plan plus petit que la séquence (1080×1920 dans
        # une séquence 2160×3840) sans échelle, ou à 100 %, était agrandi par Premiere
        # (« Mettre à l'échelle de l'image » / préférence « Échelle par défaut »), ce que
        # le XML ne dit pas : sans ça, il arrivait à moitié de la taille, au milieu.
        smaller = (bool(media.width and media.height) and media.width <= width
                   and media.height <= height and (media.width < width or media.height < height))
        native = item.scale is None or abs(float(item.scale) - 100.0) < 0.01
        if item.fit_frame or (imported.source_app == "premiere" and native and smaller):
            scale = 100.0
        elif item.scale is None:
            scale = 100.0 / fit if imported.source_app == "premiere" and not media.is_image else 100.0
        elif imported.source_app == "premiere":
            scale = item.scale / max(0.0001, fit)
        else:
            scale = item.scale
        clip = TimelineClip(
            id=str(uuid.uuid4()), media_id=media.id, timeline_start_us=max(0, item.start_us),
            source_in_us=max(0, item.in_us), source_out_us=_source_out(item),
            track=video_track_id(number), muted=(vi not in voiced) and media.has_audio,
            scale_percent=max(1.0, min(1000.0, scale)),
            position_x=float(item.center[0]) * width, position_y=float(item.center[1]) * height)
        if abs(item.speed - 100.0) > 0.01:
            clip.speed_percent = _cutdeck_speed(item.speed)
        if item.rotation and hasattr(clip, "rotation_degrees"):
            clip.rotation_degrees = float(item.rotation)
        volume = voiced.get(vi, item.volume_db) or 0.0
        if volume:
            clip.volume_db = max(-60.0, min(12.0, volume))
        if not item.enabled and hasattr(clip, "opacity_percent"):
            clip.opacity_percent = 0.0

        timeline.clips.append(clip)
        placed += 1
    timeline.video_track_count = max(timeline.video_track_count, max_video)
    for number in range(1, max_video + 1):
        timeline.track_state(video_track_id(number))

    # pistes audio : la n-ième piste qui sert → A1, A2, A3
    order: list[int] = []
    for item in free_audio:
        if item.track not in order:
            order.append(item.track)
    dropped = 0
    for item in sorted(free_audio, key=lambda c: c.start_us):
        media = media_by_path.get(item.path)
        if media is None:
            continue
        wanted = min(order.index(item.track), MAX_AUDIO_TRACKS - 1)
        candidates = [wanted] + [i for i in range(MAX_AUDIO_TRACKS) if i != wanted]
        length = max(40_000, item.end_us - item.start_us)
        target = None
        for index in candidates:
            track = AUDIO_TRACK_FIRST + index
            busy = any(c.track == track and c.timeline_start_us < item.start_us + length
                       and item.start_us < c.timeline_end_us for c in timeline.clips)
            if not busy:
                target = track
                break
        if target is None:
            dropped += 1
            continue
        timeline.audio_track_count = max(timeline.audio_track_count, target - AUDIO_TRACK_FIRST + 1)
        timeline.track_state(target)
        clip = TimelineClip(
            id=str(uuid.uuid4()), media_id=media.id, timeline_start_us=max(0, item.start_us),
            source_in_us=max(0, item.in_us), source_out_us=_source_out(item),
            track=target, volume_db=max(-60.0, min(12.0, item.volume_db)))
        if abs(item.speed - 100.0) > 0.01:
            clip.speed_percent = _cutdeck_speed(item.speed)

        timeline.clips.append(clip)
        placed += 1
    if dropped:
        notes.append(f"{dropped} son(s) non posé(s) : Cuvio a {MAX_AUDIO_TRACKS} pistes audio")
    for time_us, name in imported.markers:
        project.markers.append(Marker(time_us=int(time_us), name=str(name or "")))
    from cuvio.core.timeline_repair import repair_overlaps

    fps = imported.fps or (25, 1)
    fixes = repair_overlaps(timeline, frame_us=int(1_000_000 * fps[1] / max(1, fps[0])))
    if fixes:
        notes.append(f"{len(fixes)} chevauchement(s) de plans corrigé(s)")
    return placed, notes


__all__ += ["find_media_file", "offline_asset", "build_timeline"]
