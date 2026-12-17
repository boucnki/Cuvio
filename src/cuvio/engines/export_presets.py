"""Export presets, quality levels and encoders (V0.6.0).

Everything the export window offers is described here, independently of the
FFmpeg graph: a preset gives a frame (size and shape), a codec, a container
and a quality level; :func:`build_export_settings` turns that choice into the
``ExportSettings`` the engine renders.

* Frame — « comme le projet », or a box (1080p, 4K, 720p…) that follows the
  project orientation, or a fixed shape (9:16, 1:1, 16:9).  When the shape
  differs from the project, the picture is fitted with black bars, a blurred
  copy of itself, or cropped at the centre.
* Codecs — H.264 and H.265 by the graphics card (NVENC, Quick Sync, AMF) when
  it really works, else by the processor; ProRes and DNxHR for editing
  software; GIF; audio only (MP3, WAV, AAC).
* Quality — four levels (Léger, Équilibré, Haute, Maximale), or a target file
  size (the « Discord » preset) which gives an exact bitrate.
"""
from __future__ import annotations

import subprocess
import threading
from dataclasses import dataclass, replace
from typing import TYPE_CHECKING

if TYPE_CHECKING:  # pragma: no cover
    from cuvio.core.models import Project
    from cuvio.engines.export_engine import ExportSettings

QUALITY_LEVELS = ("light", "balanced", "high", "max")
QUALITY_LABELS = {
    "light": "Léger",
    "balanced": "Équilibré",
    "high": "Haute",
    "max": "Maximale",
}
FIT_MODES = ("contain", "blur", "crop", "follow")
FIT_LABELS = {
    "contain": "Bandes noires",
    "blur": "Fond flou",
    "crop": "Recadrer au centre",
    "follow": "Recadrer en suivant le visage",
}
CODEC_LABELS = {
    "h264": "H.264 (compatible partout)",
    "hevc": "H.265 (fichier plus léger)",
    "prores": "ProRes 422 (montage pro)",
    "dnxhr": "DNxHR (montage pro)",
    "gif": "GIF animé",
    "none": "Audio seul",
}
CONTAINERS = {
    "h264": ("mp4", "mov", "mkv"),
    "hevc": ("mp4", "mov", "mkv"),
    "prores": ("mov", "mkv"),
    "dnxhr": ("mov", "mkv"),
    "gif": ("gif",),
    "none": ("mp3", "wav", "m4a"),
}
CONTAINER_LABELS = {
    "mp4": "MP4 (.mp4)", "mov": "QuickTime (.mov)", "mkv": "Matroska (.mkv)",
    "gif": "GIF (.gif)", "mp3": "MP3 (.mp3)", "wav": "WAV (.wav)", "m4a": "AAC (.m4a)",
}
# Short side of the « résolution » choices (the long side follows the shape).
RESOLUTION_CHOICES = (
    ("preset", "Comme le préréglage", 0),
    ("project", "Comme le projet", -1),
    ("2160", "4K (2160p)", 2160),
    ("1440", "1440p", 1440),
    ("1080", "1080p", 1080),
    ("720", "720p", 720),
    ("480", "480p", 480),
)
FPS_CHOICES = (("project", "Comme le projet"), ("24", "24"), ("25", "25"),
               ("30", "30"), ("50", "50"), ("60", "60"))

# x264 CRF / preset, x265 CRF, NVENC / QSV constant quality per level.
_X264 = {"light": (26, "veryfast"), "balanced": (23, "veryfast"),
         "high": (20, "veryfast"), "max": (17, "medium")}
_X265 = {"light": (30, "fast"), "balanced": (27, "fast"),
         "high": (24, "fast"), "max": (20, "medium")}
_HW_CQ = {"light": 31, "balanced": 27, "high": 23, "max": 19}
_AUDIO_BITRATE = {"light": "128k", "balanced": "160k", "high": "192k", "max": "320k"}
_PRORES_PROFILE = {"light": 1, "balanced": 2, "high": 3, "max": 3}
_DNXHR_PROFILE = {"light": "dnxhr_lb", "balanced": "dnxhr_sq",
                  "high": "dnxhr_hq", "max": "dnxhr_hqx"}
# Bits per pixel and frame used for the size estimate (H.264 at 1080p).
_H264_BPP = {"light": 0.045, "balanced": 0.07, "high": 0.10, "max": 0.16}
SAFETY_TARGET = 0.92  # target-size exports aim slightly under the limit
MIN_TARGET_KBPS = 120
MAX_TARGET_KBPS = 8000  # a short clip does not need more to look good


@dataclass(frozen=True, slots=True)
class ExportPreset:
    key: str
    label: str
    hint: str
    codec: str = "h264"
    container: str = "mp4"
    # "project", or a fixed shape "9:16" / "1:1" / "16:9".
    shape: str = "project"
    # Short side of the frame; 0 = project size.
    short_side: int = 0
    quality: str = "high"
    fit: str = "contain"
    target_size_mb: float = 0.0
    fps: int = 0  # 0 = project
    hardware: bool = True


PRESETS: tuple[ExportPreset, ...] = (
    ExportPreset("project", "Comme le projet — recommandé",
                 "Même taille et même cadence que le projet, MP4 H.264."),
    ExportPreset("youtube_1080", "YouTube 1080p",
                 "1080p, MP4 H.264, qualité haute.", short_side=1080),
    ExportPreset("youtube_4k", "YouTube 4K",
                 "2160p, MP4 H.264. Un projet plus petit est agrandi.",
                 short_side=2160),
    ExportPreset("vertical", "TikTok, Reels, Shorts (9:16)",
                 "1080 × 1920. Une vidéo horizontale est placée sur un fond flou.",
                 shape="9:16", short_side=1080, fit="blur"),
    ExportPreset("square", "Instagram carré (1:1)",
                 "1080 × 1080. Une vidéo non carrée est placée sur un fond flou.",
                 shape="1:1", short_side=1080, fit="blur"),
    ExportPreset("discord", "Discord, messagerie (10 Mo max)",
                 "720p, débit calculé pour rester sous 10 Mo.",
                 short_side=720, quality="balanced", target_size_mb=10.0),
    ExportPreset("archive", "Archive (H.265, qualité maximale)",
                 "Taille du projet, H.265, fichier plus léger à qualité égale.",
                 codec="hevc", quality="max"),
    ExportPreset("prores", "Montage pro — ProRes 422 HQ (.mov)",
                 "Très haute qualité pour un autre logiciel. Fichiers très lourds.",
                 codec="prores", container="mov", quality="high", hardware=False),
    ExportPreset("dnxhr", "Montage pro — DNxHR HQ (.mov)",
                 "Équivalent de ProRes, lu partout sous Windows. Fichiers très lourds.",
                 codec="dnxhr", container="mov", quality="high", hardware=False),
    ExportPreset("gif", "GIF animé",
                 "640 px, 15 images/s, sans son. Idéal pour un extrait court.",
                 codec="gif", container="gif", short_side=360, quality="balanced",
                 fps=15, hardware=False),
    ExportPreset("mp3", "Audio seul — MP3",
                 "Le son du montage, sans l'image.", codec="none", container="mp3",
                 hardware=False),
    ExportPreset("wav", "Audio seul — WAV",
                 "Le son du montage sans compression.", codec="none",
                 container="wav", hardware=False),
)
PRESET_KEYS = tuple(preset.key for preset in PRESETS)


def preset_for(key: str) -> ExportPreset:
    for preset in PRESETS:
        if preset.key == key:
            return preset
    return PRESETS[0]


@dataclass(frozen=True, slots=True)
class ExportChoice:
    """What the user picked: a preset and its optional overrides."""

    preset: str = "project"
    quality: str | None = None
    codec: str | None = None
    container: str | None = None
    resolution: str = "preset"  # key of RESOLUTION_CHOICES
    fps: str = "project"        # key of FPS_CHOICES
    fit: str | None = None
    hardware: bool | None = None
    range_start_us: int = 0
    range_end_us: int = 0       # 0 = until the end

    def resolved(self) -> dict:
        preset = preset_for(self.preset)
        codec = self.codec if self.codec in CONTAINERS else preset.codec
        containers = CONTAINERS[codec]
        container = self.container if self.container in containers else (
            preset.container if preset.container in containers else containers[0]
        )
        return {
            "preset": preset,
            "codec": codec,
            "container": container,
            "quality": self.quality if self.quality in QUALITY_LEVELS else preset.quality,
            "fit": self.fit if self.fit in FIT_MODES else preset.fit,
            "hardware": preset.hardware if self.hardware is None else bool(self.hardware),
        }


# ---------------------------------------------------------------------------
# Frame sizes


def _even(value: float) -> int:
    return max(2, int(round(value / 2.0)) * 2)


def _shape_ratio(shape: str, project_width: int, project_height: int) -> float:
    if shape == "9:16":
        return 9 / 16
    if shape == "1:1":
        return 1.0
    if shape == "16:9":
        return 16 / 9
    return max(1, project_width) / max(1, project_height)


def output_frame(
    shape: str, short_side: int, project_width: int, project_height: int
) -> tuple[int, int]:
    """Final picture size (even numbers)."""

    project_width, project_height = max(2, project_width), max(2, project_height)
    ratio = _shape_ratio(shape, project_width, project_height)
    if short_side <= 0:
        if shape == "project":
            # Same rounding as the historical profiles (down to even).
            return max(2, project_width // 2 * 2), max(2, project_height // 2 * 2)
        # Fixed shape at the size of the project's short side.
        short_side = min(project_width, project_height)
    if ratio >= 1.0:
        return _even(short_side * ratio), _even(short_side)
    return _even(short_side), _even(short_side / ratio)


def composition_frame(
    output_width: int, output_height: int, project_width: int, project_height: int,
    fit: str,
) -> tuple[int, int]:
    """Size at which the montage is drawn before fitting into the output.

    It keeps the project shape, so titles, subtitles and keyframes scale
    uniformly.  « Recadrer » covers the output (then cropped), the others fit
    inside it (bars or blurred background around).
    """

    project_ratio = max(2, project_width) / max(2, project_height)
    output_ratio = output_width / max(1, output_height)
    if abs(project_ratio - output_ratio) < 0.01:
        return output_width, output_height
    cover = fit in ("crop", "follow")
    if (project_ratio > output_ratio) != cover:
        return output_width, _even(output_width / project_ratio)
    return _even(output_height * project_ratio), output_height


# ---------------------------------------------------------------------------
# Encoders


_PROBE_LOCK = threading.Lock()
_PROBE_CACHE: dict[str, dict[str, str | None]] = {}
# V1.6.0 : la carte la plus puissante d'abord (NVIDIA, AMD, puis Intel souvent intégrée).
_HW_CANDIDATES = {
    "h264": ("h264_nvenc", "h264_amf", "h264_qsv"),
    "hevc": ("hevc_nvenc", "hevc_amf", "hevc_qsv"),
}
_SOFTWARE = {"h264": "libx264", "hevc": "libx265", "prores": "prores_ks",
             "dnxhr": "dnxhd", "gif": "gif"}


def _hidden_flags() -> int:
    from cuvio.infrastructure.ffmpeg_tools import HIDDEN_PROCESS_FLAGS
    return HIDDEN_PROCESS_FLAGS


def _encoder_list(ffmpeg: str) -> str:
    try:
        result = subprocess.run(
            [ffmpeg, "-hide_banner", "-encoders"], capture_output=True, timeout=15,
            creationflags=_hidden_flags(),
        )
        return result.stdout.decode("utf-8", "replace")
    except (OSError, subprocess.SubprocessError):
        return ""


def _encoder_works(ffmpeg: str, encoder: str) -> bool:
    """A listed hardware encoder may still have no card behind it."""

    try:
        result = subprocess.run(
            [ffmpeg, "-hide_banner", "-loglevel", "error", "-f", "lavfi",
             "-i", "color=c=black:s=256x256:r=30:d=0.2", "-c:v", encoder,
             "-pix_fmt", "yuv420p", "-f", "null", "-"],
            capture_output=True, timeout=20, creationflags=_hidden_flags(),
        )
        if result.returncode != 0:
            # V1.5.0 : pourquoi la carte refuse (pilote trop ancien pour ce FFmpeg…),
            # noté dans le diagnostic au lieu d'un simple « non ».
            text = (result.stderr or b"").decode("utf-8", "replace").strip().splitlines()
            _ENCODER_FAILURES[encoder] = " | ".join(text[-2:])[:300]
        return result.returncode == 0
    except (OSError, subprocess.SubprocessError) as exc:
        _ENCODER_FAILURES[encoder] = repr(exc)[:300]
        return False


_ENCODER_FAILURES: dict[str, str] = {}


def probe_encoders(ffmpeg: str) -> dict[str, str | None]:
    """Available encoders: ``{"h264_hw": "h264_nvenc"|None, "libx265": ...}``.

    Cached for the whole session (a hardware test takes about a second).
    """

    with _PROBE_LOCK:
        if ffmpeg in _PROBE_CACHE:
            return dict(_PROBE_CACHE[ffmpeg])
    listing = _encoder_list(ffmpeg) if ffmpeg else ""
    if " libx264 " not in listing and " aac " not in listing:
        return {}  # FFmpeg did not answer: unknown, software encoders

    def listed(name: str) -> bool:
        return f" {name} " in listing

    found: dict[str, str | None] = {}
    for codec, names in _HW_CANDIDATES.items():
        found[f"{codec}_hw"] = next(
            (name for name in names if listed(name) and _encoder_works(ffmpeg, name)),
            None,
        )
    for name in ("libx264", "libx265", "prores_ks", "dnxhd", "gif",
                 "libmp3lame", "aac", "pcm_s16le"):
        found[name] = name if listed(name) else None
    with _PROBE_LOCK:
        _PROBE_CACHE[ffmpeg] = dict(found)
    try:
        from cuvio.services.diagnostic_service import diagnostic_log
        diagnostic_log("export_encoders", ffmpeg=ffmpeg, encoders=found,
                       refused=dict(_ENCODER_FAILURES))
    except Exception:  # noqa: BLE001 - diagnostics never block an export
        pass
    return found


def codec_available(codec: str, encoders: dict[str, str | None] | None) -> bool:
    if codec == "none" or not encoders:
        return True  # unknown: everything is offered, FFmpeg will tell
    return bool(encoders.get(_SOFTWARE[codec]) or encoders.get(f"{codec}_hw"))


def pick_encoder(codec: str, hardware: bool, encoders: dict[str, str | None] | None) -> str:
    if codec == "none":
        return ""
    if hardware and encoders and encoders.get(f"{codec}_hw"):
        return str(encoders[f"{codec}_hw"])
    software = _SOFTWARE[codec]
    if encoders is None or encoders.get(software) or not encoders.get(f"{codec}_hw"):
        return software
    return str(encoders[f"{codec}_hw"])


def audio_codec_for(container: str, encoders: dict[str, str | None] | None) -> tuple[str, str]:
    """(codec, container actually used) for the sound."""

    if container == "wav":
        return "pcm_s16le", container
    if container == "mp3":
        if not encoders or encoders.get("libmp3lame"):
            return "libmp3lame", "mp3"
        return "aac", "m4a"
    return "aac", container


def is_hardware_encoder(encoder: str) -> bool:
    return encoder.endswith(("_nvenc", "_qsv", "_amf"))


def video_encoder_arguments(settings: "ExportSettings") -> list[str]:
    """``-c:v …`` arguments for the settings (without the pixel format)."""

    encoder = settings.video_encoder
    quality = settings.quality if settings.quality in QUALITY_LEVELS else "high"
    bitrate = int(settings.target_bitrate_kbps)
    if encoder == "libx264":
        arguments = ["-c:v", "libx264", "-preset", settings.preset]
        if bitrate > 0:
            return arguments + _bitrate_arguments(bitrate)
        return arguments + ["-crf", str(settings.crf)]
    if encoder == "libx265":
        crf, preset = _X265[quality]
        arguments = ["-c:v", "libx265", "-preset", preset, "-x265-params", "log-level=error"]
        arguments += _bitrate_arguments(bitrate) if bitrate > 0 else ["-crf", str(crf)]
        return arguments + (["-tag:v", "hvc1"] if settings.container in ("mp4", "mov") else [])
    if encoder.endswith("_nvenc"):
        arguments = ["-c:v", encoder, "-preset", "p6" if quality == "max" else "p5",
                     "-tune", "hq", "-rc", "vbr", "-spatial-aq", "1"]
        if bitrate > 0:
            arguments += _bitrate_arguments(bitrate)
        else:
            arguments += ["-cq", str(_HW_CQ[quality] + (1 if encoder.startswith("hevc") else 0)),
                          "-b:v", "0"]
        if encoder.startswith("hevc") and settings.container in ("mp4", "mov"):
            arguments += ["-tag:v", "hvc1"]
        return arguments
    if encoder.endswith("_qsv"):
        arguments = ["-c:v", encoder, "-preset", "medium"]
        arguments += _bitrate_arguments(bitrate) if bitrate > 0 else [
            "-global_quality", str(_HW_CQ[quality])]
        return arguments
    if encoder.endswith("_amf"):
        arguments = ["-c:v", encoder, "-quality", "quality" if quality == "max" else "balanced"]
        if bitrate > 0:
            return arguments + ["-rc", "vbr_peak"] + _bitrate_arguments(bitrate)
        qp = str(_HW_CQ[quality])
        return arguments + ["-rc", "cqp", "-qp_i", qp, "-qp_p", qp]
    if encoder == "prores_ks":
        return ["-c:v", "prores_ks", "-profile:v", str(_PRORES_PROFILE[quality]),
                "-vendor", "apl0"]
    if encoder == "dnxhd":
        return ["-c:v", "dnxhd", "-profile:v", _DNXHR_PROFILE[quality]]
    if encoder == "gif":
        return ["-c:v", "gif"]
    if encoder == "png":
        return ["-c:v", "png", "-frames:v", "1", "-update", "1"]
    if encoder == "mjpeg":
        return ["-c:v", "mjpeg", "-q:v", "2", "-frames:v", "1", "-update", "1"]
    return ["-c:v", encoder]


def _bitrate_arguments(kbps: int) -> list[str]:
    return ["-b:v", f"{kbps}k", "-maxrate", f"{round(kbps * 1.5)}k",
            "-bufsize", f"{kbps * 2}k"]


def pixel_format(settings: "ExportSettings") -> str | None:
    codec = settings.video_codec
    if codec == "prores":
        return "yuv422p10le"
    if codec == "dnxhr":
        return "yuv422p10le" if settings.quality == "max" else "yuv422p"
    if codec == "image":
        return "yuvj444p" if settings.container == "jpg" else "rgb24"
    if codec in ("gif", "none"):
        return None
    return "yuv420p"


def audio_arguments(settings: "ExportSettings") -> list[str]:
    codec = settings.audio_codec
    if codec == "pcm_s16le":
        return ["-c:a", "pcm_s16le"]
    return ["-c:a", codec, "-b:a", settings.audio_bitrate]


def container_arguments(settings: "ExportSettings") -> list[str]:
    if settings.container in ("mp4", "mov", "m4a"):
        return ["-movflags", "+faststart"]
    if settings.container == "gif":
        return ["-loop", "0"]
    return []


# ---------------------------------------------------------------------------
# Settings


def range_duration_us(project: "Project", start_us: int, end_us: int) -> tuple[int, int]:
    """Clamped (start, end) of the exported zone."""

    total = int(project.timeline.duration_us)
    start = max(0, min(int(start_us), total))
    end = total if int(end_us) <= 0 else max(0, min(int(end_us), total))
    if end - start < 100_000:
        return 0, total
    return start, end


def target_bitrate_kbps(size_mb: float, duration_us: int, audio_kbps: int) -> int:
    seconds = max(0.5, duration_us / 1_000_000)
    total_kbps = size_mb * 8 * 1024 * SAFETY_TARGET / seconds
    return max(MIN_TARGET_KBPS, min(MAX_TARGET_KBPS, int(total_kbps - audio_kbps)))


def _kbps(text: str) -> int:
    try:
        return int(str(text).rstrip("k"))
    except ValueError:
        return 192


def build_export_settings(
    project: "Project",
    choice: ExportChoice,
    encoders: dict[str, str | None] | None = None,
) -> "ExportSettings":
    from cuvio.engines.export_engine import ExportSettings

    values = choice.resolved()
    preset: ExportPreset = values["preset"]
    codec, quality, fit = values["codec"], values["quality"], values["fit"]
    container = values["container"]
    ps = project.settings
    short_side = preset.short_side
    resolution = dict((key, side) for key, _label, side in RESOLUTION_CHOICES).get(
        choice.resolution, 0)
    if resolution == -1:
        short_side = 0
    elif resolution > 0:
        short_side = resolution
    output_width, output_height = output_frame(preset.shape, short_side, ps.width, ps.height)
    width, height = composition_frame(output_width, output_height, ps.width, ps.height, fit)
    if choice.fps in ("24", "25", "30", "50", "60"):
        fps_numerator, fps_denominator = int(choice.fps), 1
    elif preset.fps:
        fps_numerator, fps_denominator = preset.fps, 1
    else:
        fps_numerator, fps_denominator = ps.fps_numerator, ps.fps_denominator
    start, end = range_duration_us(project, choice.range_start_us, choice.range_end_us)
    if start == 0 and end == project.timeline.duration_us:
        start = end = 0
    duration = (end - start) if end else project.timeline.duration_us
    audio_codec, container = (audio_codec_for(container, encoders)
                              if codec in ("none", "h264", "hevc")
                              else ("pcm_s16le", container))
    if codec == "none" and container == "m4a":
        audio_codec = "aac"
    audio_bitrate = _AUDIO_BITRATE[quality]
    if preset.target_size_mb:
        audio_bitrate = "128k"
    crf, x264_preset = _X264[quality]
    encoder = pick_encoder(codec, values["hardware"], encoders)
    target = 0
    if preset.target_size_mb and codec in ("h264", "hevc"):
        target = target_bitrate_kbps(preset.target_size_mb, duration, _kbps(audio_bitrate))
    label = preset.label if choice == ExportChoice(preset=preset.key) else (
        f"{preset.label} (personnalisé)")
    return ExportSettings(
        key=f"preset:{preset.key}",
        label=label,
        description=preset.hint,
        width=width,
        height=height,
        fps_numerator=fps_numerator,
        fps_denominator=fps_denominator,
        audio_sample_rate=ps.audio_sample_rate,
        preset=x264_preset,
        crf=crf,
        output_width=output_width,
        output_height=output_height,
        fit_mode=fit,
        range_start_us=start,
        range_end_us=end,
        container=container,
        video_codec=codec,
        video_encoder=encoder,
        quality=quality,
        audio_codec=audio_codec,
        audio_bitrate=audio_bitrate,
        target_bitrate_kbps=target,
        target_size_mb=preset.target_size_mb if target else 0.0,
    )


def software_fallback(settings: "ExportSettings") -> "ExportSettings":
    """Same export with the processor encoder (after a graphics-card failure)."""

    return replace(settings, video_encoder=_SOFTWARE.get(settings.video_codec, "libx264"))


def estimate_size_bytes(settings: "ExportSettings", duration_us: int) -> tuple[int, bool] | None:
    """(bytes, exact) — exact for target sizes, None when unpredictable (GIF)."""

    seconds = max(0.0, duration_us / 1_000_000)
    if seconds <= 0:
        return None
    audio_bits = 0
    if settings.audio_codec == "pcm_s16le":
        audio_bits = settings.audio_sample_rate * 16 * 2
    elif settings.video_codec != "gif":
        audio_bits = _kbps(settings.audio_bitrate) * 1000
    if settings.video_codec == "none":
        return int(audio_bits * seconds / 8), settings.audio_codec == "pcm_s16le"
    if settings.video_codec == "gif":
        return None
    width = settings.output_width or settings.width
    height = settings.output_height or settings.height
    fps = settings.fps_numerator / max(1, settings.fps_denominator)
    pixels = width * height * fps
    quality = settings.quality if settings.quality in QUALITY_LEVELS else "high"
    if settings.target_bitrate_kbps:
        video_bits = settings.target_bitrate_kbps * 1000
        return int((video_bits + audio_bits) * seconds / 8 / SAFETY_TARGET * 0.98), True
    if settings.video_codec == "prores":
        # Apple: 422 HQ ≈ 220 Mb/s at 1080p 29.97 (LT 102, 422 147).
        rate = {1: 102, 2: 147, 3: 220}[_PRORES_PROFILE[quality]] * 1e6
        video_bits = rate * pixels / (1920 * 1080 * 29.97)
    elif settings.video_codec == "dnxhr":
        rate = {"dnxhr_lb": 45, "dnxhr_sq": 145, "dnxhr_hq": 220, "dnxhr_hqx": 220}[
            _DNXHR_PROFILE[quality]] * 1e6
        video_bits = rate * pixels / (1920 * 1080 * 29.97)
    else:
        # Larger frames need fewer bits per pixel.
        scale = (1920 * 1080 / max(1, width * height)) ** 0.25
        video_bits = pixels * _H264_BPP[quality] * scale
        if settings.video_codec == "hevc":
            video_bits *= 0.6
    return int((video_bits + audio_bits) * seconds / 8), False


def format_size(byte_count: int) -> str:
    megabytes = byte_count / (1024 * 1024)
    if megabytes >= 1024:
        return f"{megabytes / 1024:.1f} Go".replace(".", ",")
    if megabytes >= 10:
        return f"{megabytes:.0f} Mo"
    return f"{megabytes:.1f} Mo".replace(".", ",")


# ---------------------------------------------------------------------------
# V0.6.1 — several formats at once, image of the playhead

# Added to the file name of the extra formats exported with the main one.
PRESET_SHORT_NAMES = {
    "project": "Projet", "youtube_1080": "YouTube 1080p", "youtube_4k": "YouTube 4K",
    "vertical": "9x16", "square": "Carré", "discord": "Discord", "archive": "Archive",
    "prores": "ProRes", "dnxhr": "DNxHR", "gif": "GIF", "mp3": "Audio", "wav": "Audio",
}


def extra_output_path(main_output, preset_key: str, container: str, taken: set) -> "Path":
    """« Film - 9x16.mp4 » next to « Film.mp4 », never twice the same name."""

    from pathlib import Path

    main_output = Path(main_output)
    base = f"{main_output.stem} - {PRESET_SHORT_NAMES.get(preset_key, preset_key)}"
    candidate = main_output.with_name(f"{base}.{container}")
    number = 2
    while str(candidate).lower() in taken:
        candidate = main_output.with_name(f"{base} ({number}).{container}")
        number += 1
    return candidate


def frame_export_settings(
    project: "Project", time_us: int, container: str = "png",
) -> "ExportSettings":
    """One image of the montage at ``time_us``, project size (V0.6.1)."""

    total = int(project.timeline.duration_us)
    frame_us = round(1_000_000 * project.settings.fps_denominator
                     / max(1, project.settings.fps_numerator))
    length = max(frame_us, 150_000)
    start = max(0, min(int(time_us), max(0, total - length)))
    container = "jpg" if container in ("jpg", "jpeg") else "png"
    base = build_export_settings(
        project, ExportChoice(preset="project", range_start_us=start,
                              range_end_us=start + length), {})
    return replace(
        base, key="frame", label="Image affichée", video_codec="image",
        video_encoder="mjpeg" if container == "jpg" else "png", container=container,
        range_start_us=start, range_end_us=min(total, start + length),
    )


__all__ = [
    "PRESET_SHORT_NAMES", "extra_output_path", "frame_export_settings",
    "CODEC_LABELS", "CONTAINERS", "CONTAINER_LABELS", "ExportChoice", "ExportPreset",
    "FIT_LABELS", "FIT_MODES", "FPS_CHOICES", "PRESETS", "PRESET_KEYS",
    "QUALITY_LABELS", "QUALITY_LEVELS", "RESOLUTION_CHOICES", "audio_arguments",
    "build_export_settings", "codec_available", "composition_frame",
    "container_arguments", "estimate_size_bytes", "format_size", "is_hardware_encoder",
    "output_frame", "pick_encoder", "pixel_format", "preset_for", "probe_encoders",
    "range_duration_us", "software_fallback", "target_bitrate_kbps",
    "video_encoder_arguments",
]
