from __future__ import annotations


# A deliberately moderate, zero-configuration voice chain.  Every filter is
# part of the standard FFmpeg build already required by Cuvio, so the button
# does not download a model and cannot block the UI with an inference step.
VOICE_ENHANCEMENT_FILTERS = (
    "highpass=f=80",
    "lowpass=f=12000",
    "afftdn=nr=10:nf=-35:tn=1",
    "acompressor=threshold=0.125:ratio=3:attack=20:release=250:makeup=1.6",
    "alimiter=limit=0.95:attack=5:release=50",
)

# The cleaned voice is also used as the control signal.  RMS detection and a
# 350 ms release make music/SFX return smoothly instead of pumping between
# words.  The background is reduced by the compressor only while voice energy
# is present; the voice signal itself is never attenuated by this stage.
DUCKING_FILTER = (
    "sidechaincompress=threshold=0.025:ratio=10:attack=30:release=350:"
    "makeup=1:knee=4:link=average:detection=rms"
)


# --------------------------------------------------------------- V0.13.5
# « Voix propre » : chaîne réglable, une intensité en façade et chaque étape
# activable dans « Avancé ». Mêmes filtres FFmpeg au lecteur et à l'export.
VOICE_STEPS: tuple[tuple[str, str, str], ...] = (
    ("denoise", "Débruitage", "Retire le souffle et le bruit de fond constant."),
    ("hum", "Anti-ronflement", "Retire le ronflement électrique (50 ou 60 Hz) et ses harmoniques."),
    ("eq", "Égaliseur voix", "Moins de « boue » vers 250 Hz, plus de présence vers 3,5 kHz."),
    ("expander", "Expandeur", "Baisse le bruit entre les phrases sans couper la voix."),
    ("compressor", "Compresseur", "Rend la voix plus régulière : les passages faibles s’entendent mieux."),
    ("deesser", "De-esser", "Adoucit les « s » et « ch » sifflants."),
)
VOICE_INTENSITIES = ("light", "normal", "strong")
VOICE_INTENSITY_LABELS = {"light": "Léger", "normal": "Normal", "strong": "Fort"}
DEFAULT_VOICE_SETTINGS: dict = {
    "intensity": "normal",
    "denoise": True,
    "hum": False,
    "hum_hz": 50,
    "eq": True,
    "expander": True,
    "compressor": True,
    "deesser": True,
    # V0.13.6 : gain de la voix (« Égaliser le volume ») avant le compresseur
    # et le limiteur : au-delà des +6 dB du clip, sans saturer.
    "gain_db": 0.0,
}


def normalized_voice_settings(settings: dict | None) -> dict:
    values = dict(DEFAULT_VOICE_SETTINGS)
    for key, value in dict(settings or {}).items():
        if key in values:
            values[key] = value
    if values["intensity"] not in VOICE_INTENSITIES:
        values["intensity"] = "normal"
    values["hum_hz"] = 60 if int(values.get("hum_hz") or 50) == 60 else 50
    for key, _label, _tip in VOICE_STEPS:
        values[key] = bool(values[key])
    try:
        values["gain_db"] = round(max(-20.0, min(24.0, float(values.get("gain_db") or 0.0))), 1)
    except (TypeError, ValueError):
        values["gain_db"] = 0.0
    return values


def voice_chain_filters(settings: dict | None) -> tuple[str, ...]:
    """Filtres FFmpeg de « Voix propre » (V0.13.5)."""

    values = normalized_voice_settings(settings)
    level = VOICE_INTENSITIES.index(values["intensity"])   # 0, 1, 2
    filters = ["highpass=f=80"]
    if values["hum"]:
        base = values["hum_hz"]
        filters += [f"bandreject=f={base * n}:width_type=q:w=12" for n in (1, 2, 3, 4)]
    if values["denoise"]:
        reduction = (6, 10, 16)[level]
        filters.append(f"afftdn=nr={reduction}:nf=-35:tn=1")
    if values["expander"]:
        # Porte douce (rapport 2, 12 dB au plus) : un expandeur vers le bas.
        range_gain = (0.4, 0.25, 0.16)[level]
        filters.append(
            f"agate=threshold=0.012:ratio=2:range={range_gain}:attack=8:release=220:knee=4")
    if values["eq"]:
        mud, presence = ((-1.5, 1.5), (-2.5, 2.5), (-3.5, 4.0))[level]
        filters.append(f"equalizer=f=250:t=q:w=1.1:g={mud}")
        filters.append(f"equalizer=f=3500:t=q:w=1.0:g={presence}")
    if values["deesser"]:
        intensity = (0.25, 0.4, 0.6)[level]
        filters.append(f"deesser=i={intensity}:m=0.5:f=0.5:s=o")
    if values["gain_db"]:
        filters.append(f"volume={values['gain_db']:.1f}dB")
    if values["compressor"]:
        ratio, makeup = ((2.0, 1.3), (3.0, 1.6), (4.5, 2.0))[level]
        filters.append(
            f"acompressor=threshold=0.125:ratio={ratio}:attack=20:release=250:makeup={makeup}")
    filters.append("alimiter=limit=0.95:attack=5:release=50")
    return tuple(filters)


# V0.13.6 : « Comparer » : le lecteur joue les voix sans « Voix propre »
# (« * » = toutes). L'export ne lit jamais cet ensemble.
PREVIEW_VOICE_BYPASS: set[str] = set()


def preview_voice_bypassed(clip) -> bool:
    return "*" in PREVIEW_VOICE_BYPASS or str(getattr(clip, "id", "")) in PREVIEW_VOICE_BYPASS


def voice_enhancement_filter(clip=None) -> str:
    """Return the FFmpeg filter suffix used by an enhanced voice clip.

    Sans réglages « Voix propre » (projets d'avant V0.13.5), la chaîne
    historique est gardée telle quelle.
    """

    settings = getattr(clip, "voice_settings", None) if clip is not None else None
    if settings:
        return "," + ",".join(voice_chain_filters(settings))
    return "," + ",".join(VOICE_ENHANCEMENT_FILTERS)


def uses_sidechain_ducking(clips) -> bool:
    """Ducking automatique historique (invisible) : seulement pour les voix
    « Amélioration audio » d'avant V0.13.5, et jamais quand la musique a déjà
    ses images-clés « Musique sous la voix »."""

    clips = list(clips)
    if any(getattr(clip, "ducked_under_voice", False) for clip in clips):
        return False
    return any(
        clip.voice_enhancement_enabled and not getattr(clip, "voice_settings", None)
        for clip in clips
    )


def append_audio_mix(
    filters: list[str],
    *,
    voice_inputs: list[str],
    voice_keys: list[str],
    background_inputs: list[str],
    total_duration: str,
    final_filter: str,
    output_label: str = "aout",
    sidechain: bool = True,
) -> None:
    """Append one final mix, adding sidechain ducking only when useful."""

    if voice_inputs and background_inputs and sidechain:
        # Keep a silent timeline-length branch in both the sidechain key and
        # the final mix.  This prevents either bus from ending at a clip gap.
        filters.append("[abase]asplit=2[abase_mix][abase_key]")
        filters.append(
            "".join(["[abase_key]", *voice_keys])
            + f"amix=inputs={len(voice_keys) + 1}:duration=longest:normalize=0[duckkey]"
        )
        if len(background_inputs) == 1:
            filters.append(f"{background_inputs[0]}anull[background_bus]")
        else:
            filters.append(
                "".join(background_inputs)
                + f"amix=inputs={len(background_inputs)}:"
                "duration=longest:normalize=0[background_bus]"
            )
        filters.append(
            f"[background_bus][duckkey]{DUCKING_FILTER}[ducked_background]"
        )
        final_inputs = ["[abase_mix]", *voice_inputs, "[ducked_background]"]
    else:
        # A voice clip can be the only audio stream in a project. It is still
        # split above so the same graph works when music/SFX are later added;
        # consume the unused sidechain branch explicitly or FFmpeg rejects the
        # graph with "Filter 'asplit' ... unconnected".
        for key in voice_keys:
            filters.append(f"{key}anullsink")
        final_inputs = ["[abase]", *voice_inputs, *background_inputs]

    filters.append(
        "".join(final_inputs)
        + f"amix=inputs={len(final_inputs)}:duration=longest:normalize=0,"
        + f"atrim=duration={total_duration}{final_filter}[{output_label}]"
    )


__all__ = [
    "PREVIEW_VOICE_BYPASS",
    "preview_voice_bypassed",
    "DEFAULT_VOICE_SETTINGS",
    "VOICE_INTENSITIES",
    "VOICE_INTENSITY_LABELS",
    "VOICE_STEPS",
    "normalized_voice_settings",
    "uses_sidechain_ducking",
    "voice_chain_filters",
    "DUCKING_FILTER",
    "VOICE_ENHANCEMENT_FILTERS",
    "append_audio_mix",
    "voice_enhancement_filter",
]
