"""Lecture par fenêtres (V0.13.2).

Un long montage fait de nombreux rushes différents (un vlog de 30 minutes et
80 fichiers 4K) ouvrait **toutes** les sources dans un seul FFmpeg de lecture :
80 décodeurs matériels à initialiser, des dizaines de secondes avant la
première image, et la lecture restait sur « Chargement de la lecture… ».

La lecture est donc découpée en fenêtres qui n'ouvrent chacune qu'un petit
nombre de sources ; la fenêtre suivante est préparée pendant que la
précédente se termine, puis prend le relais à l'image (ou à l'échantillon)
près. Les coupes tombent au début d'un clip, jamais pendant une transition.
"""

from __future__ import annotations

from cuvio.core.models import Project
from cuvio.core.timecode import floor_to_frame
from cuvio.core.transitions import transition_render_window_us

# Sources différentes au plus par fenêtre (décodeurs ouverts en même temps).
MAX_VIDEO_SOURCES = 4
MAX_AUDIO_SOURCES = 8
# Clips au plus par fenêtre (taille du graphe de filtres).
MAX_WINDOW_CLIPS = 24
# Une fenêtre dure au moins 2 s (sauf la toute dernière).
MIN_WINDOW_US = 2_000_000
# V0.16.2 : un plan pris dans un original lourd (4K de téléphone) compte pour 3
# dans MAX_WINDOW_CLIPS : 8 au plus par fenêtre. Un montage musique de plans
# d'une seconde ouvrait 24 décodeurs 4K : aucune image en 25 s, « Chargement
# de la lecture… » sans fin chez Clément.
HEAVY_CLIP_WEIGHT = 3


def _relevant_clips(project: Project, kind: str):
    for clip in project.timeline.clips:
        media = project.media.get(clip.media_id)
        if media is None or clip.duration_us <= 0:
            continue
        if kind == "audio" and not media.has_audio:
            continue
        if kind == "video" and not media.has_video:
            continue
        yield clip


def playback_windows(
    project: Project,
    start_us: int,
    end_us: int | None = None,
    *,
    kind: str = "video",
    max_sources: int | None = None,
    max_clips: int | None = None,
) -> list[tuple[int, int]]:
    """Fenêtres consécutives [début, fin[ qui couvrent [start_us, end_us[."""

    timeline_end = int(project.timeline.duration_us)
    start = max(0, int(start_us))
    end = timeline_end if end_us is None else min(int(end_us), timeline_end)
    if end <= start:
        return [(start, max(start, end))]
    if max_sources is None:
        max_sources = MAX_AUDIO_SOURCES if kind == "audio" else MAX_VIDEO_SOURCES
    max_sources = max(1, int(max_sources))
    max_clips = max(1, int(MAX_WINDOW_CLIPS if max_clips is None else max_clips))
    def weight(clip) -> int:
        if kind != "video":
            return 1
        media = project.media.get(clip.media_id)
        heavy = (media is not None and not media.is_image
                 and media.width * media.height > 2560 * 1440)   # 4K, pas le 1080p
        return HEAVY_CLIP_WEIGHT if heavy else 1

    num = project.settings.fps_numerator
    den = project.settings.fps_denominator
    clips = sorted(
        (c for c in _relevant_clips(project, kind)
         if c.timeline_end_us > start and c.timeline_start_us < end),
        key=lambda c: (c.timeline_start_us, c.timeline_end_us),
    )
    busy = []   # transitions : jamais de coupe pendant l'une d'elles
    for transition in project.timeline.transitions:
        window = transition_render_window_us(project, transition)
        if window is not None:
            busy.append(window)
    candidates = sorted({
        cut
        for clip in clips
        if start < (cut := floor_to_frame(clip.timeline_start_us, num, den)) < end
        and not any(a <= cut <= b for a, b in busy)
    })

    windows: list[tuple[int, int]] = []
    window_start = start
    while window_start < end:
        active = [c for c in clips if c.timeline_end_us > window_start]
        sources: set[str] = set()
        count = 0
        pointer = 0
        last_ok = None
        first_possible = None
        fits_all = True
        for cut in candidates:
            if cut < window_start + MIN_WINDOW_US:
                continue
            while pointer < len(active) and active[pointer].timeline_start_us < cut:
                sources.add(active[pointer].media_id)
                count += weight(active[pointer])
                pointer += 1
            if first_possible is None:
                first_possible = cut
            if len(sources) <= max_sources and count <= max_clips:
                last_ok = cut
            else:
                fits_all = False
                break
        if fits_all:
            remaining = active[pointer:]
            sources.update(c.media_id for c in remaining)
            count += sum(weight(c) for c in remaining)
            fits_all = len(sources) <= max_sources and count <= max_clips
        if fits_all or (last_ok is None and first_possible is None):
            windows.append((window_start, end))
            break
        cut = last_ok if last_ok is not None else first_possible
        windows.append((window_start, cut))
        window_start = cut
    return windows


__all__ = [
    "HEAVY_CLIP_WEIGHT",
    "MAX_AUDIO_SOURCES",
    "MAX_VIDEO_SOURCES",
    "MAX_WINDOW_CLIPS",
    "MIN_WINDOW_US",
    "playback_windows",
]
