from __future__ import annotations

from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any


IMAGE_EXTENSIONS = frozenset({".png", ".jpg", ".jpeg", ".webp"})
DEFAULT_IMAGE_DURATION_US = 5_000_000
MAX_IMAGE_DURATION_US = 86_400_000_000
MAX_IMAGE_DIMENSION = 32_768
MAX_IMAGE_PIXELS = 268_435_456


# V0.18.5 : chez Clément, les rushs sont sur un disque D: externe qui s'endort :
# chaque « le fichier existe-t-il ? » pouvait geler l'interface 400-500 ms, et
# Cuvio le demande à chaque rafraîchissement (lecteur, proxys, médias hors
# ligne). Une réponse LENTE (> 40 ms) est gardée quelques secondes ; une réponse
# rapide n'est jamais gardée (un fichier déplacé se voit tout de suite).
_SLOW_STAT_S = 0.04
_ONLINE_TTL_S = 5.0
_online_cache: dict[str, tuple[float, bool]] = {}


def path_is_online(source_path: str) -> bool:
    import time

    now = time.monotonic()
    cached = _online_cache.get(source_path)
    if cached is not None and now - cached[0] < _ONLINE_TTL_S:
        return cached[1]
    started = time.monotonic()
    try:
        online = Path(source_path).is_file()
    except OSError:
        online = False
    if time.monotonic() - started > _SLOW_STAT_S:
        _online_cache[source_path] = (time.monotonic(), online)
    else:
        _online_cache.pop(source_path, None)
    return online


def forget_online_cache() -> None:
    _online_cache.clear()


@dataclass(slots=True)
class MediaAsset:
    id: str
    source_path: str
    filename: str
    duration_us: int
    width: int
    height: int
    fps_numerator: int
    fps_denominator: int = 1
    video_codec: str = "unknown"
    audio_codec: str | None = None
    has_audio: bool = False
    has_video: bool = True
    relative_path: str | None = None
    color_primaries: str = "unknown"
    color_transfer: str = "unknown"
    color_space: str = "unknown"
    color_range: str = "unknown"
    media_kind: str = "video"
    # V0.10.8 : rotation d'affichage (vidéo de téléphone tenue droite).
    # ``width``/``height`` sont déjà ceux de l'image AFFICHÉE (FFmpeg
    # tourne l'image au décodage). ``None`` : projet d'avant V0.10.8, pas
    # encore vérifié (voir ``services.media_rotation``).
    rotation: int | None = 0
    # V0.10.9 : transparence propre (PNG, ProRes 4444, WebM VP9 alpha…).
    has_alpha: bool = False
    # V0.10.10 : copie inversée d'un autre média (rembobinage) :
    # {"media_id": …, "start_us": …, "end_us": …} = passage d'origine.
    reverse_of: dict | None = None
    # V0.14.3 : « taille:sha1 du premier et du dernier Mo » pour reconnaître un
    # fichier déplacé ou renommé (``None`` : projet d'avant, ou fichier illisible).
    fingerprint: str | None = None

    @property
    def path(self) -> Path:
        return Path(self.source_path)

    @property
    def fps(self) -> float:
        if self.fps_denominator <= 0:
            return 0.0
        return self.fps_numerator / self.fps_denominator

    @property
    def is_online(self) -> bool:
        return path_is_online(self.source_path)

    @property
    def is_image(self) -> bool:
        return self.media_kind == "image"

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> MediaAsset:
        source_path = str(data["source_path"])
        inferred_kind = (
            "image"
            if Path(source_path).suffix.casefold() in IMAGE_EXTENSIONS
            else ("video" if bool(data.get("has_video", True)) else "audio")
        )
        return cls(
            id=str(data["id"]),
            source_path=source_path,
            filename=str(data.get("filename") or Path(source_path).name),
            duration_us=int(data["duration_us"]),
            width=int(data["width"]),
            height=int(data["height"]),
            fps_numerator=int(data.get("fps_numerator", 25)),
            fps_denominator=max(1, int(data.get("fps_denominator", 1))),
            video_codec=str(data.get("video_codec", "unknown")),
            audio_codec=data.get("audio_codec"),
            has_audio=bool(data.get("has_audio", False)),
            has_video=bool(data.get("has_video", True)),
            relative_path=data.get("relative_path"),
            color_primaries=str(data.get("color_primaries", "unknown")),
            color_transfer=str(data.get("color_transfer", "unknown")),
            color_space=str(data.get("color_space", "unknown")),
            color_range=str(data.get("color_range", "unknown")),
            media_kind=str(data.get("media_kind", inferred_kind)),
            has_alpha=bool(data.get("has_alpha", False)),
            reverse_of=(
                {
                    "media_id": str(data["reverse_of"].get("media_id", "")),
                    "start_us": int(data["reverse_of"].get("start_us", 0)),
                    "end_us": int(data["reverse_of"].get("end_us", 0)),
                }
                if isinstance(data.get("reverse_of"), dict) else None
            ),
            rotation=(
                _rotation(data["rotation"]) if data.get("rotation") is not None
                else (None if inferred_kind == "video" and "rotation" not in data else 0)
            ),
            fingerprint=(str(data["fingerprint"]) if data.get("fingerprint") else None),
        )


def decoder_arguments(media: "MediaAsset") -> list[str]:
    """Options de décodage placées avant ``-i`` (V0.10.9).

    Le décodeur VP9/VP8 intégré à FFmpeg ignore la transparence d'un WebM :
    seul libvpx la lit.
    """

    if media.has_alpha and not media.is_image:
        codec = media.video_codec.casefold()
        if codec == "vp9":
            return ["-c:v", "libvpx-vp9"]
        if codec == "vp8":
            return ["-c:v", "libvpx"]
    return []


def _rotation(value: Any) -> int:
    try:
        return int(round(float(value))) % 360
    except (TypeError, ValueError):
        return 0
