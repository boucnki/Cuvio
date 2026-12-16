from __future__ import annotations


PCM_FORMAT_PREFERENCE = ("s16", "f32", "s32", "u8")


def audio_output_candidate_specs(
    requested_sample_rate: int,
    preferred_sample_rate: int,
    preferred_channels: int,
    preferred_pcm_format: str,
) -> tuple[tuple[int, int, str], ...]:
    """Put ordinary stereo PCM ahead of a device's native multichannel mode."""

    requested = max(8_000, int(requested_sample_rate))
    preferred_rate = max(8_000, int(preferred_sample_rate))
    preferred_count = max(1, int(preferred_channels))
    formats = tuple(dict.fromkeys((*PCM_FORMAT_PREFERENCE, str(preferred_pcm_format))))
    rates = tuple(dict.fromkeys((requested, 48_000, 44_100, preferred_rate)))
    values: list[tuple[int, int, str]] = []
    # V0.11.1 : le format natif de la sortie, s'il est stéréo ou mono, passe
    # en premier. Les diagnostics montrent un démarrage du son en 15 à 80 ms
    # au format natif, contre 140 à 950 ms quand Windows doit convertir.
    if preferred_count in (1, 2):
        values.append((preferred_rate, preferred_count, str(preferred_pcm_format)))
    for sample_rate in rates:
        for channel_count in (2, 1):
            for pcm_format in formats:
                values.append((sample_rate, channel_count, pcm_format))
    values.append((preferred_rate, preferred_count, str(preferred_pcm_format)))
    if preferred_count not in (1, 2):
        for pcm_format in formats:
            values.append((preferred_rate, preferred_count, pcm_format))
    return tuple(dict.fromkeys(values))
