"""Generate small visual previews for imported 3D LUTs.

The preview deliberately uses the selected clip's own source frame instead of a
stock image.  FFmpeg's ``lut3d`` filter is the same implementation Cuvio uses
for playback/export, so the gallery cannot drift from the real render path.
"""
from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
import subprocess

from cuvio.core.models import MediaAsset, TimelineClip
from cuvio.engines.render_plan import hdr_to_sdr_filters
from cuvio.infrastructure.ffmpeg_tools import FFmpegTools, spawn_ffmpeg_process


@dataclass(frozen=True, slots=True)
class LutPreview:
    name: str
    path: str
    rgb: bytes
    width: int
    height: int


class LutPreviewError(RuntimeError):
    pass


class LutPreviewService:
    """Render contact-sheet batches and split them into per-LUT thumbnails."""

    PREVIEW_WIDTH = 192
    PREVIEW_HEIGHT = 108
    BATCH_SIZE = 8

    def __init__(self, tools: FFmpegTools | None = None) -> None:
        self.tools = tools or FFmpegTools.locate()
        self._process = None
        self._cancelled = False

    def cancel(self) -> None:
        self._cancelled = True
        process = self._process
        if process is not None and process.poll() is None:
            try:
                process.kill()
            except OSError:
                pass

    @staticmethod
    def source_position_us(clip: TimelineClip, timeline_position_us: int) -> int:
        """Pick the visible playhead frame, or the clip midpoint when off-clip."""
        if clip.duration_us <= 0:
            return max(0, int(clip.source_in_us))
        timeline_position_us = int(timeline_position_us)
        if clip.timeline_start_us <= timeline_position_us < clip.timeline_end_us:
            offset_us = timeline_position_us - clip.timeline_start_us
        else:
            offset_us = clip.duration_us // 2
        source_us = clip.source_in_us + offset_us
        upper = max(clip.source_in_us, clip.source_out_us - 1)
        return max(clip.source_in_us, min(source_us, upper))

    def generate(
        self,
        media: MediaAsset,
        clip: TimelineClip,
        luts: list[dict[str, str]],
        timeline_position_us: int,
    ) -> list[LutPreview]:
        if not self.tools.ffmpeg:
            raise LutPreviewError("FFmpeg est introuvable : aperçu LUT indisponible.")
        source = Path(media.source_path)
        if not source.is_file():
            raise LutPreviewError("Le média source du clip est introuvable.")

        normalized: list[tuple[str, str]] = []
        seen: set[str] = set()
        for item in luts:
            path = str(item.get("path", ""))
            if not path or path in seen or not Path(path).is_file():
                continue
            seen.add(path)
            normalized.append((str(item.get("name", "") or Path(path).stem), path))
        if not normalized:
            return []

        position_us = (
            0 if media.is_image else self.source_position_us(clip, timeline_position_us)
        )
        previews: list[LutPreview] = []
        original_added = False
        for start in range(0, len(normalized), self.BATCH_SIZE):
            if self._cancelled:
                return []
            batch = normalized[start : start + self.BATCH_SIZE]
            sheet = self._render_batch(media, position_us, batch)
            if self._cancelled:
                return []
            count = len(batch) + 1
            expected = self.PREVIEW_WIDTH * count * self.PREVIEW_HEIGHT * 3
            if len(sheet) != expected:
                raise LutPreviewError(
                    "FFmpeg a renvoyé un aperçu LUT incomplet."
                )
            if not original_added:
                previews.append(
                    LutPreview(
                        "Sans LUT",
                        "",
                        self._slice_rgb(sheet, 0, count),
                        self.PREVIEW_WIDTH,
                        self.PREVIEW_HEIGHT,
                    )
                )
                original_added = True
            for index, (name, path) in enumerate(batch, start=1):
                previews.append(
                    LutPreview(
                        name,
                        path,
                        self._slice_rgb(sheet, index, count),
                        self.PREVIEW_WIDTH,
                        self.PREVIEW_HEIGHT,
                    )
                )
        return previews

    def _render_batch(
        self,
        media: MediaAsset,
        position_us: int,
        batch: list[tuple[str, str]],
    ) -> bytes:
        branch_count = len(batch) + 1
        labels = [f"lutpreview_{index}" for index in range(branch_count)]
        base_filters = list(hdr_to_sdr_filters(media))
        base_filters.extend(
            [
                (
                    f"scale={self.PREVIEW_WIDTH}:{self.PREVIEW_HEIGHT}:"
                    "force_original_aspect_ratio=decrease"
                ),
                (
                    f"pad={self.PREVIEW_WIDTH}:{self.PREVIEW_HEIGHT}:"
                    "(ow-iw)/2:(oh-ih)/2:color=0x10141b"
                ),
                "setsar=1",
            ]
        )
        split_outputs = "".join(f"[{label}]" for label in labels)
        graph: list[str] = [
            "[0:v]" + ",".join(base_filters) + f",split={branch_count}{split_outputs}"
        ]
        outputs = ["[lutpreview_original]"]
        graph.append(f"[{labels[0]}]null[lutpreview_original]")
        for index, (_name, path) in enumerate(batch, start=1):
            output = f"lutpreview_out_{index}"
            graph.append(
                f"[{labels[index]}]lut3d=file='{self._escape_filter_path(path)}':"
                f"interp=tetrahedral[{output}]"
            )
            outputs.append(f"[{output}]")
        graph.append(
            "".join(outputs)
            + f"hstack=inputs={branch_count}[lutpreview_sheet]"
        )
        command = [
            self.tools.ffmpeg,
            "-hide_banner",
            "-loglevel",
            "error",
            "-ss",
            f"{position_us / 1_000_000:.6f}",
            "-i",
            media.source_path,
            "-an",
            "-filter_complex",
            ";".join(graph),
            "-map",
            "[lutpreview_sheet]",
            "-frames:v",
            "1",
            "-pix_fmt",
            "rgb24",
            "-f",
            "rawvideo",
            "pipe:1",
        ]
        process = spawn_ffmpeg_process(command)
        self._process = process
        try:
            stdout, stderr = process.communicate(timeout=25)
        except subprocess.TimeoutExpired as exc:
            process.kill()
            process.communicate()
            raise LutPreviewError("La génération des aperçus LUT a expiré.") from exc
        finally:
            if self._process is process:
                self._process = None
        if self._cancelled:
            return b""
        if process.returncode != 0:
            message = stderr.decode("utf-8", errors="replace").strip()
            if len(message) > 700:
                message = message[-700:]
            raise LutPreviewError(
                "Impossible de générer les aperçus LUT"
                + (f" : {message}" if message else ".")
            )
        return stdout

    def _slice_rgb(self, sheet: bytes, index: int, count: int) -> bytes:
        row_width = self.PREVIEW_WIDTH * count * 3
        item_width = self.PREVIEW_WIDTH * 3
        start_x = index * item_width
        result = bytearray(self.PREVIEW_WIDTH * self.PREVIEW_HEIGHT * 3)
        target = 0
        for row in range(self.PREVIEW_HEIGHT):
            source = row * row_width + start_x
            result[target : target + item_width] = sheet[source : source + item_width]
            target += item_width
        return bytes(result)

    @staticmethod
    def _escape_filter_path(value: str) -> str:
        normalized = str(value).replace("\\", "/")
        return normalized.replace(":", "\\:").replace("'", "\\'\\''")
