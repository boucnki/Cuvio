from __future__ import annotations

import hashlib
import json
import os
import subprocess
import threading
from uuid import uuid4
from dataclasses import dataclass
from pathlib import Path

from cuvio.services.hardware_profile import decode_hwaccel_arguments
from cuvio.core.models import MediaAsset
from cuvio.infrastructure.ffmpeg_tools import FFmpegTools, spawn_ffmpeg_process
from cuvio.engines.render_plan import hdr_to_sdr_filters
from cuvio.services.cache_manager import ProxyCacheManager


@dataclass(frozen=True, slots=True)
class PreparedProxyCommand:
    command: list[str]
    destination: Path
    temporary: Path


class PreviewProxyService:
    """Creates small, seek-friendly video-only files for live editing."""

    CACHE_VERSION = "cutdeck-proxy-v6-sdr-normalization"
    MAX_WIDTH = 960
    MAX_HEIGHT = 540
    MAX_FPS = 30.0
    RISKY_VIDEO_CODECS = {
        "av1",
        "h265",
        "hevc",
        "vp8",
        "vp9",
    }
    # V0.10.9.1 : formats que le décodeur NVIDIA (NVDEC) d'une GTX 1650 sait
    # lire. Un AV1 (vidéos YouTube récentes) n'y est pas : la voie CUDA
    # restait bloquée à 0 % chez Clément.
    NVDEC_CODECS = {"h264", "hevc", "h265", "vp8", "vp9", "mpeg1video", "mpeg2video",
                    "mpeg4", "vc1"}
    _encoder_cache: dict[str, str | None] = {}
    _encoder_lock = threading.Lock()

    def __init__(
        self,
        tools: FFmpegTools | None = None,
        cache_root: str | Path | None = None,
    ) -> None:
        self.tools = tools or FFmpegTools.locate()
        self.cache_root = (
            Path(cache_root)
            if cache_root is not None
            else self._default_cache_root()
        )
        self.cache_manager = ProxyCacheManager(self.cache_root)

    def maintain_cache(self) -> dict[str, int]:
        return self.cache_manager.prune()

    def needs_proxy(self, media: MediaAsset) -> bool:
        if media.is_image or not media.has_video or not media.is_online:
            return False
        if media.has_alpha:
            # V0.10.9 : un proxy H.264 perdrait la transparence.
            return False
        return bool(
            media.video_codec.casefold() in self.RISKY_VIDEO_CODECS
            or media.width > self.MAX_WIDTH
            or media.height > self.MAX_HEIGHT
            or media.fps > self.MAX_FPS
        )

    def proxy_path(
        self,
        media: MediaAsset,
        fps_numerator: int = 30,
        fps_denominator: int = 1,
    ) -> Path:
        source = media.path.resolve()
        fps_numerator = max(1, int(fps_numerator))
        fps_denominator = max(1, int(fps_denominator))
        try:
            stat = source.stat()
            signature = (
                f"{source}|{stat.st_size}|{stat.st_mtime_ns}|"
                f"{self.CACHE_VERSION}|{fps_numerator}/{fps_denominator}"
            )
            # V0.10.8 : un proxy de vidéo tournée fait par la voie GPU
            # complète était couché ; la rotation change la clé (les autres
            # proxys restent valables).
            if media.rotation:
                signature += f"|rot{int(media.rotation)}"
        except OSError:
            signature = (
                f"{source}|missing|{self.CACHE_VERSION}|"
                f"{fps_numerator}/{fps_denominator}"
            )
        digest = hashlib.sha256(signature.encode("utf-8")).hexdigest()[:24]
        return self.cache_root / f"{digest}.preview.mp4"

    def cached_proxy(
        self,
        media: MediaAsset,
        fps_numerator: int = 30,
        fps_denominator: int = 1,
    ) -> Path | None:
        path = self.proxy_path(media, fps_numerator, fps_denominator)
        try:
            return path if path.is_file() and path.stat().st_size > 1_024 else None
        except OSError:
            return None

    def build_command(
        self,
        media: MediaAsset,
        *,
        hardware_decode: bool,
        fps_numerator: int = 30,
        fps_denominator: int = 1,
        full_gpu: bool = False,
        cuda_decode: bool = False,
        ranges: list[tuple[int, int]] | None = None,
    ) -> PreparedProxyCommand:
        """Commande FFmpeg du proxy de lecture.

        ``full_gpu`` (V0.10.5) : décodage, réduction ET encodage sur la carte
        NVIDIA (CUDA + scale_cuda + NVENC), sans aller-retour des images 4K
        par le processeur. Un rush 4K de 62 s prenait 5 minutes sur le PC de
        Clément pendant la lecture ; si cette voie échoue, l'appelant retombe
        sur la commande habituelle.
        """
        if not self.tools.ffmpeg:
            raise RuntimeError("FFmpeg est introuvable pour créer le proxy.")
        fps_numerator = max(1, int(fps_numerator))
        fps_denominator = max(1, int(fps_denominator))
        destination = (
            self.range_proxy_path(media, fps_numerator, fps_denominator, ranges)
            if ranges else
            self.proxy_path(media, fps_numerator, fps_denominator)
        )
        destination.parent.mkdir(parents=True, exist_ok=True)
        # Multiple windows/processes may request the same deterministic cache
        # entry. Each producer owns its staging file, then publishes atomically.
        temporary = destination.with_name(f"{destination.stem}.{uuid4().hex}.tmp.mp4")
        command = [
            self.tools.ffmpeg,
            "-hide_banner",
            "-loglevel",
            "error",
            "-nostdin",
        ]
        encoder = self._hardware_h264_encoder() if hardware_decode else None
        codec = media.video_codec.casefold()
        # V0.11.3 : voie « carte graphique » selon le PC (CUDA, QSV, D3D11).
        card = self._card_path(media) if full_gpu else None
        if full_gpu and card is None:
            raise RuntimeError("Pas de voie carte graphique pour ce fichier.")
        if cuda_decode and (
            self._profile_backend() != "cuda"
            or (codec not in self.NVDEC_CODECS and codec != "unknown")
        ):
            raise RuntimeError("Décodage NVIDIA indisponible.")
        if full_gpu and card[0] != "cuda":
            return self._card_command(
                command, media, destination, temporary, encoder, card,
                ranges=ranges, fps=(fps_numerator, fps_denominator),
            )
        if ranges:
            return self._range_command(
                command, media, destination, temporary, encoder,
                ranges=ranges, fps=(fps_numerator, fps_denominator),
                full_gpu=full_gpu, cuda_decode=cuda_decode,
                hardware_decode=hardware_decode,
            )
        if full_gpu:
            if encoder != "h264_nvenc":
                # Carte NVIDIA sans NVENC utilisable : réduction sur la carte,
                # encodage par le meilleur encodeur disponible.
                return self._card_command(
                    command, media, destination, temporary, encoder, card,
                    ranges=None, fps=(fps_numerator, fps_denominator),
                )
            command.extend(["-hwaccel", "cuda", "-hwaccel_output_format", "cuda"])
            command.extend([
                "-i", media.source_path, "-map", "0:v:0", "-an",
                "-vf",
                "scale_cuda=w='min(960,iw)':h='min(540,ih)':"
                "force_original_aspect_ratio=decrease:force_divisible_by=2:"
                "interp_algo=bilinear:format=yuv420p,"
                f"fps={fps_numerator}/{fps_denominator}",
                *self._encoder_arguments(encoder),
                "-g", "15", "-keyint_min", "15", "-sc_threshold", "0", "-bf", "0",
                "-movflags", "+faststart", "-y", str(temporary),
            ])
            return PreparedProxyCommand(command, destination, temporary)
        if cuda_decode:
            # Décodage NVIDIA (images rapatriées pour la réduction et la
            # rotation éventuelle) : sûr même pour une vidéo de téléphone
            # tournée, que la voie GPU complète ne sait pas pivoter.
            if encoder != "h264_nvenc":
                raise RuntimeError("Décodage CUDA indisponible.")
            command.extend(["-hwaccel", "cuda"])
        elif hardware_decode:
            command.extend(decode_hwaccel_arguments(media.video_codec))
        command.extend(
            [
                "-i",
                media.source_path,
                "-map",
                "0:v:0",
                "-an",
                "-vf",
                (",".join(hdr_to_sdr_filters(media)) + ","
                 if hdr_to_sdr_filters(media) else "")
                + "scale=w='min(960,iw)':h='min(540,ih)':"
                "force_original_aspect_ratio=decrease:"
                "force_divisible_by=2:flags=bilinear,"
                f"fps={fps_numerator}/{fps_denominator}",
                *self._encoder_arguments(encoder),
                "-g",
                "15",
                "-keyint_min",
                "15",
                "-sc_threshold",
                "0",
                "-bf",
                "0",
                "-pix_fmt",
                "yuv420p",
                "-threads",
                "2",
                "-movflags",
                "+faststart",
                "-y",
                str(temporary),
            ]
        )
        return PreparedProxyCommand(command, destination, temporary)

    # -- V0.10.6 : proxys des seuls passages utilisés -----------------------
    #
    # Un rush 4K de 7 min 30 dont le montage n'utilise que 2 min prenait
    # 137 s de préparation même sur la carte NVIDIA (≈ 100 images 4K/s : la
    # limite du décodeur). On ne prépare plus que les passages utilisés
    # (+ une marge), en GARDANT leurs temps d'origine dans le fichier : le
    # lecteur y cherche les mêmes instants que dans l'original.

    RANGE_MARGIN_US = 2_000_000
    RANGE_QUANTUM_US = 5_000_000
    RANGE_JOIN_US = 10_000_000
    RANGE_MAX_COUNT = 6
    RANGE_MIN_MEDIA_US = 90_000_000
    RANGE_FULL_RATIO = 0.6

    def plan_ranges(
        self, media: MediaAsset, used: list[tuple[int, int]], *, margin_us: int | None = None
    ) -> list[tuple[int, int]] | None:
        """Passages à préparer (temps source, µs), ou None pour tout le fichier."""

        duration = max(1, int(media.duration_us))
        if duration < self.RANGE_MIN_MEDIA_US or not used:
            return None
        margin = self.RANGE_MARGIN_US if margin_us is None else int(margin_us)
        quantum = self.RANGE_QUANTUM_US
        spans = []
        for start, end in used:
            a = max(0, int(start) - margin) // quantum * quantum
            b = min(duration, -(-(int(end) + margin) // quantum) * quantum)
            if b > a:
                spans.append([a, b])
        spans.sort()
        merged: list[list[int]] = []
        for a, b in spans:
            if merged and a - merged[-1][1] <= self.RANGE_JOIN_US:
                merged[-1][1] = max(merged[-1][1], b)
            else:
                merged.append([a, b])
        while len(merged) > self.RANGE_MAX_COUNT:
            gaps = [merged[i + 1][0] - merged[i][1] for i in range(len(merged) - 1)]
            i = gaps.index(min(gaps))
            merged[i][1] = merged[i + 1][1]
            del merged[i + 1]
        if sum(b - a for a, b in merged) >= self.RANGE_FULL_RATIO * duration:
            return None
        return [(a, b) for a, b in merged]

    @staticmethod
    def ranges_cover(have: list[tuple[int, int]], need: list[tuple[int, int]]) -> bool:
        return all(any(a <= na and nb <= b for a, b in have) for na, nb in need)

    def range_proxy_path(
        self, media: MediaAsset, fps_numerator: int, fps_denominator: int,
        ranges: list[tuple[int, int]],
    ) -> Path:
        base = self.proxy_path(media, fps_numerator, fps_denominator)
        key = ";".join(f"{a}-{b}" for a, b in ranges)
        digest = hashlib.sha256(f"{base.name}|{key}".encode("utf-8")).hexdigest()[:24]
        return self.cache_root / f"{digest}.ranges.preview.mp4"

    def _range_index_path(self, media: MediaAsset, fps_numerator: int, fps_denominator: int) -> Path:
        base = self.proxy_path(media, fps_numerator, fps_denominator)
        return base.with_name(base.name.replace(".preview.mp4", ".ranges.json"))

    def _range_index(self, media, fps_numerator, fps_denominator) -> list[dict]:
        try:
            data = json.loads(
                self._range_index_path(media, fps_numerator, fps_denominator).read_text("utf-8")
            )
            return [item for item in data if isinstance(item, dict)]
        except (OSError, ValueError, TypeError):
            return []

    def register_range_proxy(
        self, media: MediaAsset, fps_numerator: int, fps_denominator: int,
        ranges: list[tuple[int, int]], path: Path,
    ) -> None:
        entries = [
            item for item in self._range_index(media, fps_numerator, fps_denominator)
            if Path(str(item.get("path", ""))).is_file() and item.get("path") != str(path)
        ]
        entries.append({"path": str(path), "ranges": [[int(a), int(b)] for a, b in ranges]})
        index = self._range_index_path(media, fps_numerator, fps_denominator)
        temporary = index.with_name(f"{index.name}.{uuid4().hex}.tmp")
        try:
            temporary.write_text(json.dumps(entries), encoding="utf-8")
            os.replace(temporary, index)
        except OSError:
            temporary.unlink(missing_ok=True)

    def cached_range_proxy(
        self, media: MediaAsset, fps_numerator: int, fps_denominator: int,
        needed: list[tuple[int, int]] | None,
    ) -> Path | None:
        """Proxy utilisable pour ces passages : le proxy complet s'il existe,
        sinon un proxy partiel qui les couvre tous."""

        full = self.cached_proxy(media, fps_numerator, fps_denominator)
        if full is not None or not needed:
            return full
        for item in self._range_index(media, fps_numerator, fps_denominator):
            path = Path(str(item.get("path", "")))
            have = [(int(a), int(b)) for a, b in item.get("ranges", [])]
            try:
                usable = path.is_file() and path.stat().st_size > 1_024
            except OSError:
                usable = False
            if usable and self.ranges_cover(have, needed):
                return path
        return None

    def _range_command(
        self, command: list[str], media: MediaAsset, destination: Path, temporary: Path,
        encoder: str | None, *, ranges, fps, full_gpu: bool, cuda_decode: bool,
        hardware_decode: bool,
    ) -> PreparedProxyCommand:
        if (full_gpu or cuda_decode) and encoder != "h264_nvenc":
            if full_gpu:
                card = self._card_path(media)
                if card is not None:
                    return self._card_command(
                        command, media, destination, temporary, encoder, card,
                        ranges=ranges, fps=fps,
                    )
            raise RuntimeError("Voie NVIDIA indisponible.")
        if full_gpu and hdr_to_sdr_filters(media):
            raise RuntimeError("Voie GPU complète indisponible (HDR).")
        if full_gpu and media.rotation:
            raise RuntimeError("Voie GPU complète indisponible (vidéo tournée).")
        hdr = ",".join(hdr_to_sdr_filters(media))
        graph: list[str] = []
        ranges = list(ranges)
        if ranges and ranges[0][0] > 0:
            # Le fichier MP4 ramène sa première image à 0 s : une image
            # d'ancrage au tout début garde les autres passages à leur temps.
            ranges.insert(0, (0, max(1, round(1_000_000 * fps[1] / fps[0]))))
        for index, (start, end) in enumerate(ranges):
            if full_gpu:
                command.extend(["-hwaccel", "cuda", "-hwaccel_output_format", "cuda"])
            elif cuda_decode:
                command.extend(["-hwaccel", "cuda"])
            elif hardware_decode:
                command.extend(decode_hwaccel_arguments(media.video_codec))
            command.extend([
                "-ss", f"{start / 1_000_000:.6f}", "-t", f"{(end - start) / 1_000_000:.6f}",
                "-i", media.source_path,
            ])
            scale = (
                "scale_cuda=w='min(960,iw)':h='min(540,ih)':force_original_aspect_ratio=decrease:"
                "force_divisible_by=2:interp_algo=bilinear:format=yuv420p"
                if full_gpu else
                (hdr + "," if hdr else "")
                + "scale=w='min(960,iw)':h='min(540,ih)':force_original_aspect_ratio=decrease:"
                "force_divisible_by=2:flags=bilinear"
            )
            graph.append(
                f"[{index}:v:0]{scale},fps={fps[0]}/{fps[1]},"
                f"setpts=PTS-STARTPTS+{start / 1_000_000:.6f}/TB[p{index}]"
            )
        labels = "".join(f"[p{i}]" for i in range(len(ranges)))
        graph.append(
            f"{labels}interleave=nb_inputs={len(ranges)}[pout]" if len(ranges) > 1
            else "[p0]null[pout]"
        )
        command.extend([
            "-filter_complex", ";".join(graph), "-map", "[pout]", "-an",
            *self._encoder_arguments(encoder),
            "-g", "15", "-keyint_min", "15", "-sc_threshold", "0", "-bf", "0",
            *([] if full_gpu else ["-pix_fmt", "yuv420p"]),
            # Les temps d'origine sont gardés (trous entre les passages).
            "-fps_mode", "passthrough",
            "-movflags", "+faststart", "-y", str(temporary),
        ])
        return PreparedProxyCommand(command, destination, temporary)

    # --- V0.11.3 : n'importe quelle carte -------------------------------------

    def _profile(self):
        if not self.tools.ffmpeg:
            return None
        from cuvio.services.hardware_profile import current_profile

        return current_profile(self.tools.ffmpeg)

    def _profile_backend(self) -> str | None:
        profile = self._profile()
        return profile.scale_backend if profile is not None else None

    def _card_path(self, media: MediaAsset) -> tuple[str, str | None, list[str]] | None:
        """(voie, écriture des filtres, codecs) si la carte peut traiter ce fichier."""

        profile = self._profile()
        if profile is None or not profile.scale_backend:
            return None
        codec = media.video_codec.casefold()
        if (codec not in set(profile.scale_codecs) and codec != "unknown") \
                or media.rotation or media.has_alpha:
            return None
        if hdr_to_sdr_filters(media):
            return None
        return profile.scale_backend, profile.scale_template, list(profile.scale_codecs)

    def _card_command(
        self, command: list[str], media: MediaAsset, destination: Path, temporary: Path,
        encoder: str | None, card, *, ranges, fps,
    ) -> PreparedProxyCommand:
        """Proxy décodé et réduit par la carte (toutes marques), puis encodé."""

        from cuvio.services.hardware_profile import fit_size, hwaccel_arguments, scale_chain

        backend, template, _codecs = card
        width, height = fit_size(media.width, media.height, 960, 540)
        chain = scale_chain(backend, width, height, template)
        ranges = list(ranges or [])
        graph: list[str] = []
        if ranges:
            if ranges[0][0] > 0:
                ranges.insert(0, (0, max(1, round(1_000_000 * fps[1] / fps[0]))))
            for index, (start, end) in enumerate(ranges):
                command.extend(hwaccel_arguments(backend))
                command.extend([
                    "-ss", f"{start / 1_000_000:.6f}", "-t", f"{(end - start) / 1_000_000:.6f}",
                    "-i", media.source_path,
                ])
                graph.append(
                    f"[{index}:v:0]{chain},fps={fps[0]}/{fps[1]},"
                    f"setpts=PTS-STARTPTS+{start / 1_000_000:.6f}/TB[p{index}]"
                )
            labels = "".join(f"[p{i}]" for i in range(len(ranges)))
            graph.append(
                f"{labels}interleave=nb_inputs={len(ranges)}[pout]" if len(ranges) > 1
                else "[p0]null[pout]"
            )
            command.extend(["-filter_complex", ";".join(graph), "-map", "[pout]",
                            "-fps_mode", "passthrough"])
        else:
            command.extend(hwaccel_arguments(backend))
            command.extend(["-i", media.source_path, "-map", "0:v:0",
                            "-vf", f"{chain},fps={fps[0]}/{fps[1]}"])
        command.extend([
            "-an", *self._encoder_arguments(encoder),
            "-g", "15", "-keyint_min", "15", "-sc_threshold", "0", "-bf", "0",
            "-pix_fmt", "yuv420p", "-movflags", "+faststart", "-y", str(temporary),
        ])
        return PreparedProxyCommand(command, destination, temporary)

    def _hardware_h264_encoder(self) -> str | None:
        with self._encoder_lock:
            if self.tools.ffmpeg in self._encoder_cache:
                return self._encoder_cache[self.tools.ffmpeg]
            process = None
            try:
                process = spawn_ffmpeg_process(
                    [self.tools.ffmpeg, "-hide_banner", "-encoders"]
                )
                stdout, _stderr = process.communicate(timeout=10)
                listing = stdout.decode("utf-8", errors="replace")
            except (OSError, subprocess.SubprocessError):
                listing = ""
                if process is not None and process.poll() is None:
                    process.kill()
                    process.wait()
            # V0.11.3 : encodeur VRAIMENT utilisable (petit encodage d'essai),
            # pas seulement présent dans la liste de FFmpeg.
            encoder = None
            if any(name in listing for name in ("h264_nvenc", "h264_qsv", "h264_amf")):
                from cuvio.engines.export_presets import probe_encoders

                encoder = probe_encoders(self.tools.ffmpeg).get("h264_hw")
            self._encoder_cache[self.tools.ffmpeg] = encoder
            return encoder

    @staticmethod
    def _encoder_arguments(encoder: str | None) -> list[str]:
        if encoder == "h264_nvenc":
            return ["-c:v", encoder, "-preset", "p1", "-cq", "28"]
        if encoder == "h264_qsv":
            return [
                "-c:v", encoder, "-preset", "veryfast",
                "-global_quality", "28",
            ]
        if encoder == "h264_amf":
            return ["-c:v", encoder, "-quality", "speed", "-qp_i", "28"]
        return [
            "-c:v", "libx264", "-preset", "ultrafast",
            "-crf", "28", "-tune", "fastdecode",
        ]

    @staticmethod
    def _default_cache_root() -> Path:
        local_data = os.environ.get("LOCALAPPDATA")
        if local_data:
            return Path(local_data) / "Cuvio" / "PreviewCache"
        return Path.home() / ".cache" / "cuvio" / "preview"
