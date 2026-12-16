from __future__ import annotations

from pathlib import Path

from cuvio.core.models import MediaAsset, Project
from cuvio.infrastructure.ffprobe_service import FFprobeService


STANDARD_SEQUENCE_RATES: tuple[tuple[int, int], ...] = (
    (24000, 1001), (24, 1), (25, 1), (30000, 1001), (30, 1),
    (50, 1), (60000, 1001), (60, 1), (120000, 1001), (120, 1),
)


def normalized_sequence_rate(numerator: int, denominator: int) -> tuple[int, int]:
    """Snap noisy VFR probe averages to a stable editing time base.

    Phone recordings often report values such as 30.0505 fps.  Using that raw
    average as the sequence clock guarantees drift against 30 fps preview and
    audio.  Only close values are snapped; genuinely unusual frame rates remain
    untouched.
    """
    numerator = max(1, int(numerator or 25))
    denominator = max(1, int(denominator or 1))
    value = numerator / denominator
    closest = min(
        STANDARD_SEQUENCE_RATES,
        key=lambda rate: abs(value - rate[0] / rate[1]),
    )
    target = closest[0] / closest[1]
    # V0.15.1 : les téléphones (fréquence variable) donnent des moyennes comme
    # 23,68 ou 25,83 i/s ; jusqu'à 8 % d'écart, on prend la fréquence standard.
    exact = abs(value - round(value)) < 0.01  # 48, 90 i/s : choix délibéré
    if abs(value - target) <= 0.12 or (not exact and abs(value - target) / target <= 0.08):
        return closest
    if not exact:
        # V0.16.4 : moyenne d'une vidéo à fréquence variable loin de tout
        # standard (27,35 i/s chez Clément : téléphone à 30 i/s qui perd des
        # images dans le noir). La vraie fréquence est au-dessus de la moyenne :
        # le premier standard supérieur. Une fréquence bizarre empêchait l'export
        # en morceaux (aucune coupure ne tombait pile sur une image).
        above = [rate for rate in STANDARD_SEQUENCE_RATES if rate[0] / rate[1] >= value - 0.12]
        if above and value < 61:
            return min(above, key=lambda rate: rate[0] / rate[1])
    return numerator, denominator


def adopt_media_format(project: Project, asset: MediaAsset) -> bool:
    """Séquence neuve (``format_auto``) : prend la taille et la fréquence du
    premier média vidéo posé. Renvoie Vrai si les réglages ont changé."""

    settings = project.settings
    if not settings.format_auto or not asset.has_video or asset.is_image:
        return False
    if any(project.timeline.is_video_track(clip.track) for clip in project.timeline.clips):
        return False
    settings.format_auto = False
    # ``width``/``height`` sont déjà ceux de l'image affichée (rotation comprise).
    width, height = int(asset.width or 0), int(asset.height or 0)
    if width > 0 and height > 0:
        settings.width = width
        settings.height = height
    if asset.fps_numerator and asset.fps_denominator:
        fps_numerator, fps_denominator = normalized_sequence_rate(
            asset.fps_numerator, asset.fps_denominator)
        settings.fps_numerator = fps_numerator
        settings.fps_denominator = fps_denominator
    return True


class MediaLibrary:
    def __init__(self, probe_service: FFprobeService | None = None) -> None:
        self.probe_service = probe_service or FFprobeService()

    def import_file(
        self, project: Project, path: str | Path
    ) -> tuple[MediaAsset, bool]:
        resolved = str(Path(path).expanduser().resolve())
        for asset in project.media.values():
            if asset.source_path.casefold() == resolved.casefold():
                return asset, False

        asset = self.probe_service.probe(resolved)
        # V0.14.3 : empreinte pour retrouver le fichier s'il déménage.
        from cuvio.services.media_relink import media_fingerprint

        asset.fingerprint = media_fingerprint(resolved)
        project.media[asset.id] = asset
        # V0.14.6 : le format de la séquence n'est plus fixé à l'import mais
        # quand le premier clip vidéo est posé sur une séquence neuve
        # (``adopt_media_format``), comme dans Premiere.
        project.touch()
        return asset, True
