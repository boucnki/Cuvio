"""Entrées FFmpeg partagées et pistes audio en « concat » (V0.9.3).

Jusqu'à V0.9.2, l'export et l'audio de la lecture ouvraient **une entrée
FFmpeg par clip** (``-ss … -t … -i fichier``).  Sur un long montage coupé
(centaines de clips d'une même vidéo) :

* chaque entrée crée son propre décodeur, qui garde quelques images décodées
  en mémoire : 100 clips d'une vidéo 1080p faisaient monter l'export à ~6 Go
  (il était tué faute de mémoire) ; en 4K c'est bien pire ;
* la ligne de commande grossit d'environ 90 caractères par clip : sous
  Windows elle dépasse la limite de 32 767 caractères vers 350 clips et
  FFmpeg ne démarre même plus ;
* l'audio de la lecture mélangeait un flux par clip (``adelay`` + ``amix``) :
  ~18 ms de démarrage par clip, soit plusieurs secondes avant le son.

Ici, les clips qui se suivent dans la timeline **et** dans la source sont
regroupés sur une seule entrée (un seul décodeur, lu dans l'ordre), et chaque
piste audio est mise bout à bout (``concat``) avec des silences exacts à
l'échantillon près, comme la vidéo de l'aperçu depuis V0.9.0.1.
"""

from __future__ import annotations

from dataclasses import dataclass, field, fields, replace

from cuvio.core.models import Project, TimelineClip

# Écart de source au-delà duquel un nouveau décodeur est ouvert (décoder un
# passage supprimé ne coûte que du temps, jamais de mémoire).
DEFAULT_MERGE_GAP_US = 4_000_000
# Chevauchement de source toléré entre deux clips d'une même entrée : les
# images communes sont gardées en attente le temps de ce chevauchement.
SOURCE_OVERLAP_TOLERANCE_US = 200_000
# Tolérance de chevauchement dans la timeline (une image à 30 i/s).
TIMELINE_TOLERANCE_US = 34_000


@dataclass
class SourceInput:
    media_id: str
    source_path: str
    start_us: int
    end_us: int
    clip_ids: list[str] = field(default_factory=list)
    shared: bool = True  # False : image ou image figée (entrée dédiée)
    last_timeline_end_us: int = 0
    last_source_end_us: int = 0
    # V0.12.5 : (début timeline - début source) des clips à vitesse normale de
    # l'entrée — une copie du même passage (calque du sujet) rejoint l'entrée.
    offsets: list[int] = field(default_factory=list)

    @property
    def duration_us(self) -> int:
        return max(1, self.end_us - self.start_us)


def _plan(project: Project, clips: list[TimelineClip], gap_us: int) -> list[SourceInput]:
    inputs: list[SourceInput] = []
    open_runs: dict[str, list[SourceInput]] = {}
    ordered = sorted(clips, key=lambda c: (c.timeline_start_us, c.track, c.id))
    for clip in ordered:
        media = project.media[clip.media_id]
        if media.is_image or clip.is_freeze_frame:
            inputs.append(SourceInput(
                media_id=clip.media_id, source_path=media.source_path,
                start_us=int(clip.source_in_us), end_us=int(clip.source_out_us),
                clip_ids=[clip.id], shared=False,
            ))
            continue
        best: SourceInput | None = None
        offset = int(clip.timeline_start_us) - int(clip.source_in_us)
        plain = abs(float(clip.speed_percent) - 100.0) < 1e-6
        if plain:
            # Copie d'un passage déjà lu (même position source/timeline) :
            # elle réutilise le décodeur au lieu d'en ouvrir un second.
            for run in open_runs.get(clip.media_id, []):
                if any(abs(offset - known) <= 1_000 for known in run.offsets) \
                        and run.start_us - SOURCE_OVERLAP_TOLERANCE_US <= clip.source_in_us \
                        and clip.source_out_us <= run.end_us + SOURCE_OVERLAP_TOLERANCE_US:
                    best = run
                    break
        for run in ([] if best is not None else open_runs.get(clip.media_id, [])):
            if clip.timeline_start_us + TIMELINE_TOLERANCE_US < run.last_timeline_end_us:
                continue
            if clip.source_in_us + SOURCE_OVERLAP_TOLERANCE_US < run.last_source_end_us:
                continue
            if clip.source_in_us - run.last_source_end_us > gap_us:
                continue
            if best is None or run.last_source_end_us > best.last_source_end_us:
                best = run
        if best is None:
            best = SourceInput(
                media_id=clip.media_id, source_path=media.source_path,
                start_us=int(clip.source_in_us), end_us=int(clip.source_out_us),
            )
            inputs.append(best)
            open_runs.setdefault(clip.media_id, []).append(best)
        best.clip_ids.append(clip.id)
        if plain:
            best.offsets.append(offset)
        best.start_us = min(best.start_us, int(clip.source_in_us))
        best.end_us = max(best.end_us, int(clip.source_out_us))
        best.last_timeline_end_us = max(best.last_timeline_end_us, int(clip.timeline_end_us))
        best.last_source_end_us = max(best.last_source_end_us, int(clip.source_out_us))
    return inputs


def plan_source_inputs(
    project: Project,
    clips: list[TimelineClip],
    *,
    merge_gap_us: int = DEFAULT_MERGE_GAP_US,
    max_shared_inputs: int = 0,
    max_merge_gap_us: int = 600_000_000,
) -> list[SourceInput]:
    """Regroupe les clips sur le moins d'entrées possible.

    Avec ``max_shared_inputs``, l'écart de regroupement est doublé tant qu'il
    y a trop de décodeurs (dans la limite de ``max_merge_gap_us``).
    """

    gap = max(0, int(merge_gap_us))
    plan = _plan(project, clips, gap)
    while max_shared_inputs > 0 and gap < max_merge_gap_us:
        if sum(1 for item in plan if item.shared) <= max_shared_inputs:
            break
        gap = min(max_merge_gap_us, max(1_000_000, gap * 2))
        plan = _plan(project, clips, gap)
    return plan


def input_arguments(item: SourceInput, seconds) -> list[str]:
    if not item.shared and item.end_us <= item.start_us:
        return ["-i", item.source_path]
    return ["-ss", seconds(item.start_us), "-t", seconds(item.duration_us), "-i", item.source_path]


class StreamFanout:
    """Distribue un flux d'entrée à plusieurs clips (``split``/``asplit``).

    Les étiquettes sont réservées pendant la construction du graphe ; les
    lignes ``split`` sont écrites à la fin, quand on sait combien de clips
    utilisent réellement chaque entrée (une sortie non branchée est refusée
    par FFmpeg).
    """

    def __init__(self, kind: str) -> None:
        if kind not in ("v", "a"):
            raise ValueError(kind)
        self.kind = kind
        self._labels: dict[int, list[str]] = {}

    def take(self, input_index: int) -> str:
        labels = self._labels.setdefault(int(input_index), [])
        label = f"{self.kind}src{input_index}_{len(labels)}"
        labels.append(label)
        return label

    def lines(self) -> list[str]:
        result: list[str] = []
        for index, labels in sorted(self._labels.items()):
            source = f"[{index}:{self.kind}:0]"
            if len(labels) == 1:
                result.append(f"{source}{'anull' if self.kind == 'a' else 'null'}[{labels[0]}]")
            else:
                result.append(
                    f"{source}{'asplit' if self.kind == 'a' else 'split'}={len(labels)}"
                    + "".join(f"[{label}]" for label in labels)
                )
        return result


def sample_at(time_us: int, sample_rate: int) -> int:
    return int(round(int(time_us) * int(sample_rate) / 1_000_000))


@dataclass
class AudioSegment:
    clip: TimelineClip
    chain: str  # "[entrée]…filtres" sans étiquette de sortie
    voice: bool


def append_audio_lanes(
    filters: list[str],
    segments: list[AudioSegment],
    *,
    sample_rate: int,
    sample_format: str,
    namespace: str = "al",
) -> tuple[list[str], list[str], list[str]]:
    """Met les clips audio bout à bout par piste (voix / fond séparés).

    Chaque clip est complété ou coupé au nombre exact d'échantillons de sa
    place dans la timeline ; les trous sont des silences exacts.  Renvoie
    ``(voice_inputs, voice_keys, background_inputs)`` pour ``append_audio_mix``.
    """

    fmt = (
        f"aformat=sample_fmts={sample_format}:sample_rates={sample_rate}:"
        "channel_layouts=stereo"
    )
    lanes: dict[tuple[int, bool], list[list[AudioSegment]]] = {}
    for segment in sorted(segments, key=lambda s: (s.clip.timeline_start_us, s.clip.id)):
        key = (int(segment.clip.track), bool(segment.voice))
        group = lanes.setdefault(key, [])
        start = sample_at(segment.clip.timeline_start_us, sample_rate)
        for lane in group:
            last = lane[-1].clip
            if sample_at(last.timeline_end_us, sample_rate) <= start:
                lane.append(segment)
                break
        else:
            group.append([segment])
    voice_inputs: list[str] = []
    voice_keys: list[str] = []
    background_inputs: list[str] = []
    number = 0
    for (track, voice), group in sorted(lanes.items()):
        for lane_index, lane in enumerate(group):
            labels: list[str] = []
            cursor = 0
            for segment in lane:
                start = sample_at(segment.clip.timeline_start_us, sample_rate)
                end = sample_at(segment.clip.timeline_end_us, sample_rate)
                if start > cursor:
                    gap = f"{namespace}g{number}"
                    filters.append(
                        f"anullsrc=r={sample_rate}:cl=stereo,{fmt},"
                        f"atrim=end_sample={start - cursor},asetpts=PTS-STARTPTS[{gap}]"
                    )
                    labels.append(gap)
                    cursor = start
                count = end - cursor
                label = f"{namespace}c{number}"
                number += 1
                if count <= 0:
                    filters.append(f"{segment.chain},anullsink")
                    continue
                skip = cursor - start
                filters.append(
                    # asetpts=N/SR/TB : un passage sans aucun son (au-delà de la
                    # fin du fichier) donne quand même un silence bien daté —
                    # deux passages vides de suite faisaient échouer concat.
                    f"{segment.chain},{fmt},asetpts=PTS-STARTPTS,apad,asetpts=N/SR/TB,"
                    + (f"atrim=start_sample={skip}:end_sample={end - start},"
                       if skip else f"atrim=end_sample={count},")
                    + f"asetpts=PTS-STARTPTS[{label}]"
                )
                labels.append(label)
                cursor = end
            if not labels:
                continue
            lane_label = f"{namespace}t{track}{'v' if voice else 'b'}{lane_index}"
            filters.append(
                "".join(f"[{label}]" for label in labels)
                + f"concat=n={len(labels)}:v=0:a=1,asetpts=PTS-STARTPTS[{lane_label}]"
            )
            if voice:
                filters.append(
                    f"[{lane_label}]asplit=2[{lane_label}m][{lane_label}k]"
                )
                voice_inputs.append(f"[{lane_label}m]")
                voice_keys.append(f"[{lane_label}k]")
            else:
                background_inputs.append(f"[{lane_label}]")
    return voice_inputs, voice_keys, background_inputs


# ---------------------------------------------------------------------------
# Clips vidéo identiques mis bout à bout : une seule chaîne de filtres
# ---------------------------------------------------------------------------
#
# Chaque chaîne de filtres de FFmpeg garde en réserve les images qu'elle a
# allouées (environ 4 images RGBA par clip : 33 Mo en 1080p, 130 Mo en 4K)
# jusqu'à la fin de l'export.  Un long montage découpé (silences retirés,
# jump cuts) dépassait ainsi plusieurs gigaoctets.  Les clips qui se suivent
# sans trou, viennent de la même entrée et ont exactement les mêmes réglages
# d'image sont donc rendus par UNE chaîne : ``select`` garde les passages de
# la source, ``setpts`` les recolle aux temps de la timeline.

_GROUP_IGNORED_FIELDS = frozenset({
    "id", "timeline_start_us", "source_in_us", "source_out_us",
    "volume_db", "muted", "preserve_pitch", "audio_fade_in_us", "audio_fade_out_us",
    "preview_audio_fade_in_total_us", "preview_audio_fade_in_elapsed_us",
    "voice_enhancement_enabled", "keyframe_reserve", "property_keyframes",
})


def _video_signature(clip: TimelineClip) -> tuple:
    return tuple(
        (item.name, getattr(clip, item.name))
        for item in fields(TimelineClip)
        if item.name not in _GROUP_IGNORED_FIELDS
    )


def _on_grid(value_us: int, fps_num: int, fps_den: int) -> bool:
    frame = round(int(value_us) * fps_num / (1_000_000 * fps_den))
    # Tolérance de quelques µs : les coupes successives (découpe des silences)
    # accumulent des arrondis d’une ou deux µs, sans effet sur les images.
    return abs(round(frame * 1_000_000 * fps_den / fps_num) - int(value_us)) <= 5


def _groupable(project: Project, clip: TimelineClip, transition_clip_ids: set[str]) -> bool:
    media = project.media[clip.media_id]
    return bool(
        not media.is_image
        and not clip.is_freeze_frame
        and abs(float(clip.speed_percent) - 100.0) < 1e-9
        and not any(clip.property_keyframes.values())
        and not clip.video_fade_in_us
        and not clip.video_fade_out_us
        and not clip.preview_video_fade_in_total_us
        and not clip.stabilize_mode
        and not clip.face_blur_key
        and not clip.subject_mode
        and not clip.auto_reframe
        and clip.id not in transition_clip_ids
        and clip.source_duration_us > 0
    )


def video_clip_groups(
    project: Project,
    track_clips: list[TimelineClip],
    clip_inputs: dict[str, tuple],
    fps_num: int,
    fps_den: int,
) -> list[list[TimelineClip]]:
    """Découpe les clips d'une piste (triés) en groupes rendus ensemble."""

    transition_clip_ids = {
        item
        for transition in project.timeline.transitions
        for item in (transition.outgoing_clip_id, transition.incoming_clip_id)
    }
    groups: list[list[TimelineClip]] = []
    for clip in track_clips:
        if groups:
            previous = groups[-1][-1]
            if (
                _groupable(project, clip, transition_clip_ids)
                and _groupable(project, previous, transition_clip_ids)
                and clip.media_id == previous.media_id
                and clip.id in clip_inputs and previous.id in clip_inputs
                and clip_inputs[clip.id][0] == clip_inputs[previous.id][0]
                and abs(int(clip.timeline_start_us) - int(previous.timeline_end_us)) <= 5
                and _on_grid(clip.timeline_start_us, fps_num, fps_den)
                and int(clip.source_in_us) >= int(previous.source_out_us)
                and _video_signature(clip) == _video_signature(previous)
            ):
                groups[-1].append(clip)
                continue
        groups.append([clip])
    return groups


def group_leader(group: list[TimelineClip]) -> TimelineClip:
    """Clip qui représente le groupe : mêmes réglages, durée du groupe."""

    first = group[0]
    if len(group) == 1:
        return first
    duration = int(group[-1].timeline_end_us) - int(first.timeline_start_us)
    return replace(first, source_out_us=int(first.source_in_us) + duration)


def _balanced_sum(items: list[str]) -> str:
    """Somme en arbre équilibré : l'analyseur d'expressions de FFmpeg refuse
    une chaîne de plus de 99 termes ``a+b+c…``, pas un arbre ``(a+b)+(c+d)``."""

    if len(items) == 1:
        return items[0]
    middle = len(items) // 2
    return f"({_balanced_sum(items[:middle])})+({_balanced_sum(items[middle:])})"


def group_select_filters(group: list[TimelineClip], input_start_us: int) -> str:
    """``select`` + ``setpts`` qui recollent les passages d'un groupe.

    Comme pour un clip seul (``trim`` puis ``setpts=PTS-STARTPTS``), la
    première image gardée de chaque passage tombe exactement au début de sa
    place dans la timeline, et les suivantes gardent leur espacement d'origine
    (``PREV_OUTT + T - PREV_INT``).  Ni ``select`` ni ``setpts`` ne gardent
    d'image en mémoire : un groupe de 300 passages coûte autant qu'un clip.
    """

    origin = int(group[0].timeline_start_us)
    selects: list[str] = []
    insides: list[str] = []
    stamps: list[str] = []
    for clip in group:
        start = max(0, int(clip.source_in_us) - int(input_start_us)) / 1_000_000
        end = start + clip.source_duration_us / 1_000_000
        place = (int(clip.timeline_start_us) - origin) / 1_000_000
        inside = f"gte(T,{start:.6f})*lt(T,{end:.6f})"
        insides.append(inside)
        selects.append(f"gte(t,{start:.6f})*lt(t,{end:.6f})")
        stamps.append(
            f"{inside}*if(isnan(PREV_INT)+lt(PREV_INT,{start:.6f}),"
            f"{place:.6f},PREV_OUTT+T-PREV_INT)"
        )
    return (
        "select='" + _balanced_sum(selects) + "',"
        # setpts tronque vers l'entier : +0,5 arrondit au tick le plus proche
        # (sinon l'écart d'un tick par image s'accumule au fil d'un passage).
        # Hors des passages (c'est le cas de la fin de flux), le temps continue
        # depuis la dernière image : FFmpeg reçoit une fin de flux après elle et
        # garde donc la dernière image du groupe (sinon ``fps`` la perdait).
        "setpts='(" + _balanced_sum(stamps)
        + "+(1-(" + _balanced_sum(insides) + "))"
        "*if(isnan(PREV_INT),0,PREV_OUTT+T-PREV_INT))/TB+0.5'"
    )


__all__ = [
    "group_leader",
    "group_select_filters",
    "video_clip_groups",
    "AudioSegment",
    "DEFAULT_MERGE_GAP_US",
    "SourceInput",
    "StreamFanout",
    "append_audio_lanes",
    "input_arguments",
    "plan_source_inputs",
    "sample_at",
]
