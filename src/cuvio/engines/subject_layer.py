"""Titre derrière la personne (V0.12.2).

Un titre coché « Derrière la personne » doit passer sous la personne détourée.
Le graphe ajoute pour cela une piste vidéo invisible tout en haut : une copie
de chaque clip détouré qui croise un tel titre, en « fond transparent » (seule
la personne reste, avec la même position, la même taille et les mêmes
effets). Les clips sont recopiés, pas décodés une deuxième fois : ils
partagent l'entrée du clip d'origine.

* Export : les titres « derrière » sont posés avant cette piste, les autres
  titres après.
* Lecteur (titres dessinés par Qt) : l'image sort avec, dans son canal alpha,
  la *visibilité* des titres derrière (255 - opacité de la personne). Le
  lecteur dessine ces titres à travers ce masque, puis les autres titres.
  Une image sans ce canal (alpha 255) montre simplement le titre devant.
"""
from __future__ import annotations

from dataclasses import dataclass

from cuvio.core.models import Project, TimelineClip
from cuvio.core.models.timeline import video_track_id

VIRTUAL_SUFFIX = "__sujet"


@dataclass(frozen=True, slots=True)
class SubjectLayerPlan:
    project: Project
    track: int | None              # piste de la personne (None : rien à faire)
    behind_title_ids: frozenset[str]


def behind_titles(project: Project) -> list:
    return [
        title for title in project.timeline.sorted_title_clips()
        if getattr(title, "behind_subject", False) and title.text
        and project.timeline.is_video_enabled(title.track)
    ]


def _has_masks(clip: TimelineClip) -> bool:
    if not clip.subject_key:
        return False
    try:
        from cuvio.services.subject_cutout_service import shared_service

        return shared_service().has_analysis(clip.subject_key)
    except Exception:  # noqa: BLE001
        return False


def subject_sources(project: Project, titles=None) -> list[TimelineClip]:
    """Clips détourés (masques prêts) visibles pendant un titre « derrière »."""

    titles = behind_titles(project) if titles is None else titles
    if not titles:
        return []
    spans = [(t.timeline_start_us, t.timeline_end_us) for t in titles]
    result = []
    for clip in project.timeline.sorted_clips():
        media = project.media.get(clip.media_id)
        if media is None or not media.has_video or media.is_image or clip.is_freeze_frame:
            continue
        if not project.timeline.is_video_enabled(clip.track):
            continue
        if not any(clip.timeline_start_us < end and start < clip.timeline_end_us
                   for start, end in spans):
            continue
        if _has_masks(clip):
            result.append(clip)
    return result


def with_subject_layer(project: Project) -> SubjectLayerPlan:
    """Copie du projet avec la piste « personne » en haut, si utile."""

    titles = behind_titles(project)
    sources = subject_sources(project, titles)
    if not titles or not sources:
        return SubjectLayerPlan(project, None, frozenset())
    copy = Project.from_dict(project.to_dict(include_sequences=False))
    timeline = copy.timeline
    number = timeline.video_track_count + 1
    timeline.video_track_count = number   # au-delà de la limite : piste interne
    track = video_track_id(number)
    state = timeline.track_state(track)
    state.visible = True
    spans = _merged_spans(titles, copy)
    for source in sources:
        for index, piece in enumerate(_pieces(source, spans)):
            clip = piece
            clip.id = source.id + (f"~{index}" if index else "") + VIRTUAL_SUFFIX
            clip.track = track
            clip.subject_mode = "transparent"
            clip.blend_mode = "normal"
            clip.muted = True
            clip.keep_lower_audio = True
            clip.linked_video_id = ""
            timeline.clips.append(clip)
    return SubjectLayerPlan(copy, track, frozenset(t.id for t in titles))


def _merged_spans(titles, project: Project) -> list[tuple[int, int]]:
    """Moments des titres « derrière » (2 images de marge), fusionnés."""

    settings = project.settings
    margin = int(2 * 1_000_000 * max(1, settings.fps_denominator)
                 / max(1, settings.fps_numerator))
    spans = sorted((max(0, t.timeline_start_us - margin), t.timeline_end_us + margin)
                   for t in titles)
    merged: list[tuple[int, int]] = []
    for start, end in spans:
        if merged and start <= merged[-1][1]:
            merged[-1] = (merged[-1][0], max(merged[-1][1], end))
        else:
            merged.append((start, end))
    return merged


def _trimmable(clip: TimelineClip) -> bool:
    """Clip simple : sa copie peut être limitée aux moments des titres
    (animations, effets et recadrage auto suivent le temps du clip : on garde
    alors la copie entière, comme avant)."""

    return not (clip.property_keyframes or clip.keyframe_reserve or clip.effects
                or clip.auto_reframe or clip.is_freeze_frame)


def _pieces(source: TimelineClip, spans) -> list[TimelineClip]:
    """V0.12.4 : la copie « personne » n'est calculée que pendant les titres
    derrière (avant : sur tout le clip, soit tout le travail en double)."""

    whole = TimelineClip.from_dict(source.to_dict())
    if not _trimmable(source):
        return [whole]
    start, end = int(source.timeline_start_us), int(source.timeline_end_us)
    pieces = []
    for a, b in spans:
        a, b = max(a, start), min(b, end)
        if b - a < 40_000:
            continue
        if a == start and b == end:
            return [whole]
        piece = TimelineClip.from_dict(source.to_dict())
        piece.timeline_start_us = a
        piece.source_in_us = int(source.source_in_us) + source.timeline_to_source_offset_us(a - start)
        piece.source_out_us = int(source.source_in_us) + source.timeline_to_source_offset_us(b - start)
        if piece.source_out_us > source.source_out_us:
            piece.source_out_us = int(source.source_out_us)
        if a > start:
            piece.video_fade_in_us = 0
            piece.audio_fade_in_us = 0
        if b < end:
            piece.video_fade_out_us = 0
            piece.audio_fade_out_us = 0
        piece.clamp_fades()
        pieces.append(piece)
    return pieces or [whole]


def is_virtual(clip_id: str) -> bool:
    return str(clip_id).endswith(VIRTUAL_SUFFIX)


__all__ = ["SubjectLayerPlan", "VIRTUAL_SUFFIX", "behind_titles", "is_virtual",
           "subject_sources", "with_subject_layer"]
