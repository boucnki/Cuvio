from __future__ import annotations

import json
import subprocess
from fractions import Fraction
from pathlib import Path
from typing import Any
from uuid import uuid4

from cuvio.core.exceptions import InvalidMediaError
from cuvio.core.models import MediaAsset
from cuvio.core.models.media import (
    IMAGE_EXTENSIONS,
    MAX_IMAGE_DIMENSION,
    MAX_IMAGE_DURATION_US,
    MAX_IMAGE_PIXELS,
)

from .ffmpeg_tools import HIDDEN_PROCESS_FLAGS, FFmpegTools


class FFprobeService:
    def __init__(self, tools: FFmpegTools | None = None) -> None:
        self.tools = tools or FFmpegTools.locate()

    def probe(self, source_path: str | Path) -> MediaAsset:
        path = Path(source_path).expanduser().resolve()
        if not path.is_file():
            raise InvalidMediaError(f"Fichier introuvable : {path}")
        if not self.tools.ffprobe:
            raise InvalidMediaError(
                "ffprobe est introuvable. Relancez l’installateur Cuvio."
            )

        command = [
            self.tools.ffprobe,
            "-v",
            "error",
            "-print_format",
            "json",
            "-show_format",
            "-show_streams",
            str(path),
        ]
        try:
            result = subprocess.run(
                command,
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=45,
                check=False,
                creationflags=HIDDEN_PROCESS_FLAGS,
            )
        except (OSError, subprocess.TimeoutExpired) as exc:
            raise InvalidMediaError(
                f"Impossible d’analyser {path.name} : {exc}"
            ) from exc

        if result.returncode != 0:
            detail = result.stderr.strip() or "format non reconnu"
            raise InvalidMediaError(f"Impossible d’importer {path.name} : {detail}")
        try:
            payload = json.loads(result.stdout)
        except json.JSONDecodeError as exc:
            raise InvalidMediaError(
                f"Réponse ffprobe invalide pour {path.name}."
            ) from exc
        return self._asset_from_payload(path, payload)

    def _asset_from_payload(self, path: Path, payload: dict[str, Any]) -> MediaAsset:
        streams = payload.get("streams", [])
        video = next(
            (stream for stream in streams if stream.get("codec_type") == "video"), None
        )
        audio = next(
            (stream for stream in streams if stream.get("codec_type") == "audio"), None
        )
        if video is None and audio is None:
            raise InvalidMediaError(f"{path.name} ne contient ni vidéo ni audio.")

        is_image = path.suffix.casefold() in IMAGE_EXTENSIONS
        duration = _safe_float(payload.get("format", {}).get("duration"))
        if duration <= 0:
            duration = _safe_float((video or audio or {}).get("duration"))
        if duration <= 0 and not is_image:
            raise InvalidMediaError(f"La durée de {path.name} est inconnue.")

        width = int((video or {}).get("width") or 0)
        height = int((video or {}).get("height") or 0)
        # V0.10.8 : vidéo de téléphone tenue droite = image 3840x2160 + « tourner
        # de 90° ». FFmpeg la décode déjà tournée : on garde la taille affichée.
        rotation = stream_rotation(video or {}) if not is_image else 0
        if rotation % 180 == 90:
            width, height = height, width
        if is_image:
            if video is None or width <= 0 or height <= 0:
                raise InvalidMediaError(f"L’image {path.name} est invalide.")
            if (
                width > MAX_IMAGE_DIMENSION
                or height > MAX_IMAGE_DIMENSION
                or width * height > MAX_IMAGE_PIXELS
            ):
                raise InvalidMediaError(
                    f"L’image {path.name} est trop grande ({width} × {height}). "
                    "La limite de sécurité est 32 768 px par côté et 268 mégapixels."
                )

        fps = _parse_fraction((video or {}).get("avg_frame_rate") or (video or {}).get("r_frame_rate"))
        if fps <= 0:
            fps = Fraction(25, 1)

        return MediaAsset(
            id=str(uuid4()),
            source_path=str(path),
            filename=path.name,
            duration_us=(MAX_IMAGE_DURATION_US if is_image else round(duration * 1_000_000)),
            width=width,
            height=height,
            fps_numerator=fps.numerator,
            fps_denominator=fps.denominator,
            video_codec=str((video or {}).get("codec_name") or "none"),
            audio_codec=str(audio.get("codec_name")) if audio else None,
            has_audio=audio is not None,
            has_video=video is not None,
            color_primaries=str((video or {}).get("color_primaries", "unknown")),
            color_transfer=str((video or {}).get("color_transfer", "unknown")),
            color_space=str((video or {}).get("color_space", "unknown")),
            color_range=str((video or {}).get("color_range", "unknown")),
            media_kind=("image" if is_image else ("video" if video else "audio")),
            rotation=rotation,
            has_alpha=stream_has_alpha(video or {}),
        )


_ALPHA_FORMATS = ("yuva", "rgba", "bgra", "argb", "abgr", "gbrap", "ya8", "ya16",
                  "rgba64", "bgra64", "pal8")


def stream_has_alpha(stream: dict[str, Any]) -> bool:
    """Le flux vidéo porte une transparence (V0.10.9)."""

    if not stream:
        return False
    tags = {str(k).casefold(): str(v) for k, v in (stream.get("tags") or {}).items()}
    if tags.get("alpha_mode") == "1":  # WebM VP9/VP8 avec transparence
        return True
    pix_fmt = str(stream.get("pix_fmt") or "").casefold()
    return pix_fmt.startswith(_ALPHA_FORMATS)


def stream_rotation(stream: dict[str, Any]) -> int:
    """Rotation d'affichage d'un flux ffprobe (0, 90, 180 ou 270)."""

    value: Any = None
    for item in stream.get("side_data_list", []) or []:
        if isinstance(item, dict) and item.get("rotation") is not None:
            value = item.get("rotation")
            break
    if value is None:
        value = (stream.get("tags") or {}).get("rotate")
    try:
        angle = int(round(float(value))) % 360
    except (TypeError, ValueError):
        return 0
    return min((0, 90, 180, 270, 360), key=lambda a: abs(a - angle)) % 360


def _safe_float(value: Any) -> float:
    try:
        return float(value)
    except (TypeError, ValueError):
        return 0.0


def _parse_fraction(value: Any) -> Fraction:
    try:
        if not value or str(value) in {"0/0", "N/A"}:
            return Fraction(0, 1)
        return Fraction(str(value))
    except (ValueError, ZeroDivisionError):
        return Fraction(0, 1)
