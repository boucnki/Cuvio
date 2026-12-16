"""L'oreille de Claude (V0.18.6).

Claude ne peut pas écouter : jusqu'ici il réglait la musique et les sons « à
l'aveugle » (−14 dB pour une musique, quel que soit le morceau). Cuvio rend
maintenant le son du montage comme à l'export, sans normalisation, en trois
pistes séparées (voix, musique, sons et mèmes), et le décrit : niveau de la
voix, écart voix / musique pendant qu'on parle, sons qui couvrent la voix,
saturation, trous de silence, plans dont la voix est plus faible ou plus
forte que les autres.

``fix_edit`` action ``volumes`` se sert de cette mesure pour régler la voix de
chaque plan et la musique.
"""

from __future__ import annotations

import tempfile
import time
import wave
from pathlib import Path

import numpy as np

from cuvio.claude_connector.tools import Reply, seconds

RATE = 16000
WINDOW_S = 0.5
SPEECH_DB = -42.0            # au-dessus : quelqu'un parle (fenêtre de la piste voix)
VOICE_TARGET_DB = -19.0      # RMS d'une voix bien posée (≈ −16 LUFS après export)
MUSIC_GAP_DB = 15.0          # la musique sous la voix : 15 dB plus bas
MUSIC_ALONE_DB = -20.0       # musique seule (intro, fin) : pas plus fort
GROUPS = ("voix", "musique", "sons")


def clip_group(project, clip) -> str | None:
    media = project.media.get(clip.media_id)
    if media is None or not media.has_audio or clip.muted or clip.is_freeze_frame:
        return None
    if not project.timeline.is_audio_enabled(clip.track):
        return None
    if media.has_video and not media.is_image:
        return "voix" if media.duration_us > 6_000_000 and clip.duration_us >= 1_500_000 else "sons"
    return "musique" if clip.duration_us >= 15_000_000 else "sons"


def _stem_project(project, keep_ids: set[str]):
    from cuvio.core.models import Project

    copy = Project.from_dict(project.to_dict(include_sequences=False))
    timeline = copy.timeline
    timeline.clips = [c for c in timeline.clips if c.id in keep_ids]
    timeline.transitions = [t for t in timeline.transitions
                            if t.outgoing_clip_id in keep_ids and t.incoming_clip_id in keep_ids]
    return copy


def _read_wav(path: Path) -> np.ndarray:
    with wave.open(str(path), "rb") as handle:
        data = handle.readframes(handle.getnframes())
        channels = handle.getnchannels()
    samples = np.frombuffer(data, dtype="<i2").astype(np.float32) / 32768.0
    if channels > 1:
        samples = samples.reshape(-1, channels).mean(axis=1)
    return samples


def render_stems(project, engine, cancel=None) -> dict[str, np.ndarray]:
    """Son de chaque groupe (voix, musique, sons) sur toute la durée du montage."""

    length = int(project.timeline.duration_us / 1e6 * RATE) + RATE
    groups: dict[str, set[str]] = {name: set() for name in GROUPS}
    for clip in project.timeline.clips:
        group = clip_group(project, clip)
        if group:
            groups[group].add(clip.id)
    stems = {}
    with tempfile.TemporaryDirectory(prefix="cutdeck_oreille_", ignore_cleanup_errors=True) as folder:
        for name, ids in groups.items():
            samples = np.zeros(length, np.float32)
            if ids:
                if cancel is not None and cancel.is_set():
                    raise InterruptedError("Annulé.")
                path = Path(folder) / f"{name}.wav"
                engine.render_audio_mix(_stem_project(project, ids), path, normalize=False,
                                        cancel_event=cancel)
                rendered = _read_wav(path)[:length]
                samples[: len(rendered)] = rendered
            stems[name] = samples
    return stems


def window_levels(samples: np.ndarray, window_s: float = WINDOW_S) -> tuple[np.ndarray, np.ndarray]:
    """(RMS dBFS, crête dBFS) par fenêtre."""

    size = max(1, int(RATE * window_s))
    count = max(1, int(np.ceil(len(samples) / size)))
    padded = np.zeros(count * size, np.float32)
    padded[: len(samples)] = samples
    frames = padded.reshape(count, size)
    rms = np.sqrt(np.mean(frames * frames, axis=1))
    peak = np.abs(frames).max(axis=1)
    return (20 * np.log10(np.maximum(rms, 1e-5)), 20 * np.log10(np.maximum(peak, 1e-5)))


def _range_db(levels: np.ndarray, start_us: int, end_us: int, *, percentile: float,
              floor: float = -60.0) -> float | None:
    a = int(start_us / 1e6 / WINDOW_S)
    b = max(a + 1, int(end_us / 1e6 / WINDOW_S))
    part = levels[a:b]
    part = part[part > floor]
    if part.size == 0:
        return None
    return round(float(np.percentile(part, percentile)), 1)


def describe(project, stems: dict[str, np.ndarray], *, start_s=None, end_s=None) -> dict:
    timeline = project.timeline
    duration = timeline.duration_us / 1e6
    levels = {name: window_levels(stems[name]) for name in GROUPS}
    mix = stems["voix"] + stems["musique"] + stems["sons"]
    mix_rms, mix_peak = window_levels(mix)
    voice, _ = levels["voix"]
    music, _ = levels["musique"]
    sounds, sounds_peak = levels["sons"]
    count = min(len(mix_rms), int(np.ceil(duration / WINDOW_S)))
    speaking = voice[:count] > SPEECH_DB
    problems: list[dict] = []

    def problem(at, what, fix):
        problems.append({"temps": None if at is None else round(float(at), 1),
                         "probleme": what, "corriger": fix})

    def runs(mask: np.ndarray, minimum_windows: int):
        start = None
        for index, on in enumerate(list(mask) + [False]):
            if on and start is None:
                start = index
            elif not on and start is not None:
                if index - start >= minimum_windows:
                    yield start * WINDOW_S, index * WINDOW_S
                start = None

    # -- voix -----------------------------------------------------------------------------
    per_clip = {}
    voice_clips = [c for c in timeline.sorted_clips() if clip_group(project, c) == "voix"]
    for clip in voice_clips:
        level = _range_db(voice, clip.timeline_start_us, clip.timeline_end_us, percentile=75,
                          floor=SPEECH_DB)
        if level is not None:
            per_clip[clip.id] = level
    spoken = voice[:count][speaking]
    voice_avg = round(float(np.percentile(spoken, 75)), 1) if spoken.size else None
    if voice_avg is not None:
        if voice_avg < VOICE_TARGET_DB - 6:
            problem(None, f"voix faible ({voice_avg:.0f} dBFS, visé {VOICE_TARGET_DB:.0f})",
                    "fix_edit actions=[volumes] (ou clean_audio : voix propre + gain)")
        elif voice_avg > VOICE_TARGET_DB + 5:
            problem(None, f"voix très forte ({voice_avg:.0f} dBFS)", "fix_edit actions=[volumes]")
        for clip in voice_clips:
            level = per_clip.get(clip.id)
            if level is not None and abs(level - voice_avg) > 6:
                # V0.18.8 : dire si les réglages sont déjà au bout (Claude ne savait pas
                # pourquoi fix_edit ne changeait plus rien).
                at_limit = level < voice_avg and clip.volume_db >= 5.9 and (
                    not clip.voice_enhancement_enabled
                    or float((clip.voice_settings or {}).get("gain_db", 0)) >= 23.9)
                fix = ("limite atteinte (+6 dB du clip et +24 dB de gain de voix) : la voix est "
                       "trop loin du micro ; garde le plan pour l'image avec une voix off, "
                       "sous-titre-le, ou coupe-le" if at_limit and clip.voice_enhancement_enabled
                       else "fix_edit actions=[volumes] égalise les plans (au-delà de +6 dB, il "
                       "passe par le gain de voix, jusqu'à +24 dB)")
                problem(clip.timeline_start_us / 1e6,
                        f"plan {clip.id[:8]} : voix {'plus forte' if level > voice_avg else 'plus faible'}"
                        f" que les autres ({level:+.0f} contre {voice_avg:+.0f} dBFS ; volume du "
                        f"clip {clip.volume_db:+.1f} dB)", fix)
    # -- musique ---------------------------------------------------------------------------
    music_on = music[:count] > -55
    music_clips = [c for c in timeline.clips if clip_group(project, c) == "musique"]
    gap = None
    if music_on.any():
        under = speaking & music_on
        if under.any():
            gap = round(float(np.median(voice[:count][under] - music[:count][under])), 1)
            if gap < MUSIC_GAP_DB - 4:
                for a, b in list(runs(under & (voice[:count] - music[:count] < MUSIC_GAP_DB - 4),
                                      4))[:6]:
                    problem(a, f"la musique couvre la voix de {a:.1f} à {b:.1f} s "
                            f"(seulement {gap:.0f} dB d'écart, visé {MUSIC_GAP_DB:.0f})",
                            "fix_edit actions=[volumes] (ou baisse-la : edit_clips volume_db, "
                            "add_music duck=true)")
        alone = music_on & ~speaking
        if alone.any():
            loud = float(np.percentile(music[:count][alone], 90))
            if loud > MUSIC_ALONE_DB + 4:
                problem(None, f"musique forte quand personne ne parle ({loud:.0f} dBFS)",
                        "fix_edit actions=[volumes]")
            elif loud < MUSIC_ALONE_DB - 12 and not speaking.all():
                problem(None, f"musique presque inaudible seule ({loud:.0f} dBFS) : l'intro et "
                        "les respirations sont plates", "monte-la hors des phrases "
                        "(fix_edit actions=[volumes])")
    # -- sons et mèmes ------------------------------------------------------------------------
    sound_clips = [c for c in timeline.sorted_clips() if clip_group(project, c) == "sons"]
    for clip in sound_clips:
        level = _range_db(sounds_peak, clip.timeline_start_us, clip.timeline_end_us,
                          percentile=95, floor=-55)
        if level is None:
            continue
        reference = voice_avg if voice_avg is not None else VOICE_TARGET_DB
        if level > reference + 14:
            problem(clip.timeline_start_us / 1e6,
                    f"son {project.media[clip.media_id].filename} très fort (crête {level:.0f} dBFS)",
                    f"edit_clips clip_id={clip.id} volume_db plus bas (−6 à −10)")
        elif level < reference - 10:
            problem(clip.timeline_start_us / 1e6,
                    f"son {project.media[clip.media_id].filename} trop discret, on ne l'entendra pas",
                    f"edit_clips clip_id={clip.id} volume_db plus haut")
    # -- mélange ---------------------------------------------------------------------------------
    clipped = mix_peak[:count] > -0.3
    for a, b in list(runs(clipped, 1))[:5]:
        problem(a, f"saturation vers {a:.1f} s (le son dépasse 0 dB)",
                "baisse ce qui joue là (son, musique) de 3 à 6 dB")
    silent = mix_rms[:count] < -55
    for a, b in list(runs(silent, 4))[:5]:
        if b - a >= 2.0 and a > 0.5 and b < duration - 0.5:
            problem(a, f"silence complet de {a:.1f} à {b:.1f} s", "un son d'ambiance, la musique, "
                    "ou resserre (cut_ranges)")
    # -- courbe ------------------------------------------------------------------------------------
    step = 1.0 if duration <= 150 else 2.0 if duration <= 600 else 5.0
    lo = float(start_s or 0.0)
    hi = float(end_s if end_s is not None else duration)
    per = int(step / WINDOW_S)
    curve = []
    for index in range(int(lo / WINDOW_S), min(count, int(hi / WINDOW_S)), per):
        part = slice(index, min(count, index + per))

        def level(values, part=part):
            value = float(np.max(values[part])) if values[part].size else -60.0
            return None if value <= -55 else round(value)

        curve.append([round(index * WINDOW_S, 1), level(mix_rms), level(voice), level(music),
                      level(sounds)])
    summary = {
        "voix_dbfs": voice_avg, "voix_visee_dbfs": VOICE_TARGET_DB,
        "ecart_voix_musique_db": gap, "ecart_vise_db": MUSIC_GAP_DB,
        "crete_max_dbfs": round(float(mix_peak[:count].max()), 1) if count else None,
        "parole_pourcent": round(100 * float(speaking.mean()), 0) if count else 0,
        "plans_voix": len(voice_clips), "musiques": len(music_clips), "sons": len(sound_clips),
    }
    problems.sort(key=lambda p: (p["temps"] is None, p["temps"] or 0))
    return {
        "resume": summary,
        "courbe": {"colonnes": ["temps", "melange", "voix", "musique", "sons"],
                   "pas_s": step, "valeurs_dbfs": curve,
                   "lecture": "dBFS (0 = maximum, −20 = voix normale, vide = silence)"},
        "problemes": problems[:30],
        "verdict": "Son équilibré." if not problems else
                   f"{len(problems)} point(s) : fix_edit actions=[volumes] règle voix et musique, "
                   "le reste se corrige à la main.",
        "_mesures": {"voix": per_clip, "voix_moyenne": voice_avg,
                     "musique": {c.id: _range_db(music, c.timeline_start_us, c.timeline_end_us,
                                                 percentile=90, floor=-55)
                                 for c in music_clips},
                     "gap": gap, "mesure_le": time.time(),
                     "etat": project.timeline.duration_us},
    }


class ClaudeEars:
    def __init__(self, editor) -> None:
        self.editor = editor
        self.window = editor.window
        self.last: dict | None = None
        editor.handlers["listen_audio"] = self.listen_audio

    def listen_audio(self, params: dict, reply: Reply) -> None:
        from cuvio.claude_connector.editing import ToolError
        from cuvio.core.models import Project
        from cuvio.engines.export_engine import ExportEngine

        controller = self.window.controller
        if not controller.project.timeline.clips:
            raise ToolError("Timeline vide.")
        project = Project.from_dict(controller.project.to_dict(include_sequences=False))
        tools = controller.export_engine.tools

        def work(job) -> dict:
            job.message = "Rendu du son (voix, musique, sons)…"
            engine = ExportEngine(tools)
            job.on_cancel = engine.cancel
            stems = render_stems(project, engine, cancel=job.cancel)
            job.message = "Écoute…"
            result = describe(project, stems, start_s=params.get("start"), end_s=params.get("end"))
            self.last = result.pop("_mesures")
            return result

        self.editor.listened = True
        job = self.editor.jobs.start("ecoute", "Écoute du montage", work)
        self.editor.get_job({"job_id": job.id, "wait": 45}, reply)


__all__ = ["ClaudeEars", "clip_group", "describe", "render_stems", "window_levels", "seconds"]
