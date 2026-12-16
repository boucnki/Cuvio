from __future__ import annotations

import hashlib
import json
import os
import subprocess
import tempfile
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from copy import deepcopy
from pathlib import Path

from cuvio.core.models import Project
from cuvio.engines.subtitle_render import renderable_subtitle_titles
from cuvio.infrastructure.ffmpeg_tools import HIDDEN_PROCESS_FLAGS
from cuvio.services.diagnostic_service import diagnostic_log
from cuvio.services.title_texture_cache import TitleTextureCache


class _FrameBudget:
    """Mémoire des images de sous-titres en cours, partagée par TOUS les morceaux
    d'un export (V0.18.12). Chez Clément, plusieurs morceaux × 16 images
    1080×1920 (plus leurs copies) saturaient la mémoire : MemoryError, export
    refait sans la carte graphique, 19 min au lieu de ~3. Chaque image réserve
    sa taille ; au-delà du budget, le morceau attend qu'un autre libère."""

    def __init__(self, limit_bytes: int) -> None:
        self.limit = int(limit_bytes)
        self.used = 0
        self.peak = 0
        self.forced = 0
        self._lock = threading.Condition()

    def take(self, size: int, *, wait: bool) -> int:
        size = max(1, min(int(size), self.limit))
        deadline = time.monotonic() + 3.0
        with self._lock:
            while self.used + size > self.limit:
                if not wait:
                    return 0
                if time.monotonic() >= deadline:
                    # Jamais de blocage entre morceaux qui s'attendraient l'un
                    # l'autre : après 3 s on avance quand même.
                    self.forced += 1
                    break
                self._lock.wait(0.5)
            self.used += size
            self.peak = max(self.peak, self.used)
            return size

    def give(self, size: int) -> None:
        if size:
            with self._lock:
                self.used = max(0, self.used - int(size))
                self._lock.notify_all()


def _budget_bytes() -> int:
    forced = os.environ.get("CUVIO_MEMOIRE_SOUS_TITRES_MO", "").strip()
    if forced.isdigit():
        return max(32, int(forced)) * 1024 * 1024
    return 320 * 1024 * 1024


FRAME_BUDGET = _FrameBudget(_budget_bytes())


class SubtitleTrackRenderError(RuntimeError):
    pass


class _BandOverflow(Exception):
    """A caption is taller than the estimated band: use the full frame."""


SUBTITLE_TRACK_CONTRACT = 6


def _frame_us(project: Project):
    from fractions import Fraction

    return Fraction(
        1_000_000 * max(1, int(project.settings.fps_denominator)),
        max(1, int(project.settings.fps_numerator)),
    )


def animated_windows(layer, project: Project) -> list[tuple[int, int]]:
    """Times where the caption moves (entry / exit animation), V0.4.9.0."""

    if getattr(layer, "animation", None) is None or not any(
        layer.animation.slot(category) is not None for category in ("entry", "accent", "exit")
    ):
        return []
    frame = _frame_us(project)
    plan = layer.animation_plan(project.settings.fps_numerator, project.settings.fps_denominator)
    origin = layer.timeline_start_us - round(layer._animation_preview_offset_frames * frame)
    windows = []
    for effect_range in plan.ranges:
        start = max(layer.timeline_start_us, origin + round(effect_range.start_frame * frame))
        end = min(layer.timeline_end_us, origin + round(effect_range.end_frame * frame))
        if end > start:
            windows.append((start, end))
    return windows


def layer_values(layer, project: Project, time_us: int) -> dict[str, float]:
    from cuvio.engines.title_animation_runtime import effective_title_values

    return effective_title_values(
        layer, time_us, project.settings.fps_numerator, project.settings.fps_denominator,
        project.settings.width, project.settings.height,
    )


def draw_title_texture(painter, texture, cell_width: int, cell_height: int,
                       raster_scale: float, values: dict[str, float],
                       center_x: float, center_y: float) -> None:
    """Draw a caption texture with its animated values.

    Same mathematics as the player (``FrameCanvas._title_geometry`` and
    ``_paint_title_layers``) at canvas scale 1, so the export moves exactly
    like the preview.
    """

    from math import cos, radians, sin

    from PySide6.QtCore import QRectF

    uniform = values["scale_percent"] / 100.0 / max(1.0, raster_scale)
    full_w = cell_width * uniform * values["scale_x_percent"] / 100.0
    full_h = cell_height * uniform * values["scale_y_percent"] / 100.0
    crop_left = max(0.0, min(99.0, values["crop_left_percent"]))
    crop_right = max(0.0, min(99.0 - crop_left, values["crop_right_percent"]))
    source_left = cell_width * crop_left / 100.0
    source_right = cell_width * (1.0 - crop_right / 100.0)
    source = QRectF(source_left, 0.0, max(1.0, source_right - source_left), float(cell_height))
    destination = QRectF(
        -full_w / 2.0 + full_w * crop_left / 100.0,
        -full_h / 2.0,
        max(1.0, full_w * (100.0 - crop_left - crop_right) / 100.0),
        full_h,
    )
    painter.save()
    painter.translate(center_x, center_y)
    painter.rotate(float(values["rotation_degrees"]))
    blur = float(values["directional_blur_px"])
    angle = radians(float(values["directional_blur_angle_degrees"]))
    samples = 1 if blur < 0.25 else min(9, max(3, int(blur / 3) * 2 + 1))
    painter.setOpacity(float(values["opacity_percent"]) / 100.0 / samples)
    for index in range(samples):
        ratio = 0.0 if samples == 1 else index / (samples - 1) - 0.5
        offset = blur * ratio
        painter.drawImage(
            destination.translated(cos(angle) * offset, sin(angle) * offset), texture, source
        )
    painter.restore()


def _moving_bounds(values, cell_width, cell_height, raster_scale, center_x, center_y):
    from math import cos, radians, sin

    uniform = values["scale_percent"] / 100.0 / max(1.0, raster_scale)
    half_w = cell_width * uniform * values["scale_x_percent"] / 200.0
    half_h = cell_height * uniform * values["scale_y_percent"] / 200.0
    angle = radians(values["rotation_degrees"])
    extent_y = abs(half_w * sin(angle)) + abs(half_h * cos(angle))
    blur = values["directional_blur_px"] / 2.0
    return center_y - extent_y - blur, center_y + extent_y + blur


class SubtitleTrackVideoCache:
    """Pre-render many native captions as one transparent export input.

    DirectWrite still rasterizes every distinct caption through
    ``TitleTextureCache``.  This cache only packs those exact textures onto a
    sequence-sized transparent canvas and encodes one lossless alpha video.
    The final export therefore has one subtitle input even with thousands of
    cues, instead of one FFmpeg input per cue.
    """

    def __init__(self, root: str | Path) -> None:
        self.root = Path(root)

    def key_for(self, project: Project, title_cache: TitleTextureCache, layers=None) -> str:
        if layers is None:
            layers = renderable_subtitle_titles(project)
        payload = {
            "contract": SUBTITLE_TRACK_CONTRACT,
            "size": [project.settings.width, project.settings.height],
            "fps": [
                project.settings.fps_numerator,
                project.settings.fps_denominator,
            ],
            "duration_us": project.timeline.duration_us,
            "layers": [
                {
                    "texture": title_cache.key_for(layer, project.settings),
                    "start_us": layer.timeline_start_us,
                    "duration_us": layer.duration_us,
                    "position_x": layer.position_x,
                    "position_y": layer.position_y,
                    "animation": layer.animation.to_dict(),
                    "animation_offset": layer._animation_preview_offset_frames,
                    "animation_frames": layer._animation_preview_source_frames,
                }
                for layer in layers
            ],
        }
        encoded = json.dumps(
            payload, ensure_ascii=False, sort_keys=True, separators=(",", ":")
        )
        return hashlib.sha256(encoded.encode("utf-8")).hexdigest()

    def prepare(
        self,
        project: Project,
        title_cache: TitleTextureCache,
        ffmpeg: str,
        *,
        cancel_event: threading.Event | None = None,
        prune: bool = True,
    ) -> Path | None:
        layers = renderable_subtitle_titles(project)
        duration_us = max(0, int(project.timeline.duration_us))
        if not layers or duration_us <= 0:
            return None
        key = self.key_for(project, title_cache, layers)
        self.root.mkdir(parents=True, exist_ok=True)
        output = self.root / f"{key}.mov"
        if output.is_file() and output.stat().st_size > 0:
            return output

        started = time.monotonic()
        band = self._estimate_band(project, layers, title_cache)
        try:
            frame_count = self._render(
                project, layers, title_cache, ffmpeg, output, key, band, cancel_event
            )
        except _BandOverflow:
            band = (0, 0, project.settings.width, project.settings.height)
            frame_count = self._render(
                project, layers, title_cache, ffmpeg, output, key, band, cancel_event
            )
        if prune:
            self._prune_tracks(keep=output)
        diagnostic_log(
            "subtitle_track_prerendered",
            layers=len(layers),
            frames=frame_count,
            band=list(band),
            canvas=[project.settings.width, project.settings.height],
            elapsed_ms=round((time.monotonic() - started) * 1_000),
        )
        return output

    def _prune_tracks(self, keep: Path, limit: int = 6) -> None:
        """Keep only the last few pre-rendered tracks (each can weigh GBs)."""

        try:
            tracks = sorted(
                self.root.glob("*.mov"), key=lambda path: path.stat().st_mtime, reverse=True
            )
        except OSError:
            return
        for stale in tracks[limit:]:
            if stale == keep:
                continue
            try:  # V0.16.2 : un fichier encore lu (Windows) reste pour la prochaine fois
                stale.unlink(missing_ok=True)
                self._band_path(stale).unlink(missing_ok=True)
            except OSError:
                continue

    def prune(self, limit: int = 6) -> None:
        """Ménage différé (fin d'un export en morceaux)."""

        self._prune_tracks(keep=Path("__aucun__"), limit=limit)

    @staticmethod
    def _band_path(output: Path) -> Path:
        return output.with_suffix(".band.json")

    def band_for(self, output: Path | None) -> dict | None:
        """Where the pre-rendered strip goes on the canvas (None = full frame)."""

        if output is None:
            return None
        try:
            data = json.loads(self._band_path(Path(output)).read_text(encoding="utf-8"))
            return {
                key: int(data[key]) for key in ("x", "y", "width", "height")
            } | {"canvas": [int(v) for v in data["canvas"]]}
        except (OSError, ValueError, KeyError, TypeError):
            return None

    @staticmethod
    def _estimate_band(project: Project, layers, title_cache: TitleTextureCache):
        """Horizontal strip that contains every caption (V0.4.8.5).

        The track used to be a full-frame PNG per change: 0.25–0.5 s each in
        vertical 4K.  Captions share one width and one position; their height
        only depends on the number of lines, so a sample per line count gives
        the strip.  A caption that would not fit switches to the full frame.
        """

        width, height = project.settings.width, project.settings.height
        from cuvio.engines.subtitle_render import band_sample_layer

        def look_key(layer) -> str:
            spec = getattr(layer, "_subtitle_render", None) or {}
            return json.dumps(
                [layer.style.to_dict(), spec.get("engine"), spec.get("keyword_attr"),
                 spec.get("gap_scale")],
                sort_keys=True, default=str,
            )

        # V0.4.9.11: captions may have their own style and position, so one
        # sample per (look, line count) and every distinct position count.
        samples: dict[tuple, object] = {}
        seen: set[tuple] = set()
        top, bottom = height, 0
        frame = _frame_us(project)
        for layer in layers:
            count = max(1, layer.text.count("\n") + 1)
            group = (look_key(layer), count)
            place = (group, round(layer.position_y, 2),
                     json.dumps(layer.animation.to_dict(), sort_keys=True, default=str))
            if place in seen:
                continue
            seen.add(place)
            descriptor = samples.get(group)
            if descriptor is None:
                sample = band_sample_layer(layer, count)  # V0.4.9.4: big keywords
                descriptor = title_cache.descriptor(sample, project.settings)
                samples[group] = descriptor
            y = round((height - descriptor.height) / 2 + layer.position_y)
            top = min(top, y)
            bottom = max(bottom, y + descriptor.height)
            # Entry / exit motion: include every position it travels.
            for start, end in animated_windows(layer, project):
                moment = start
                while moment < end:
                    values = layer_values(layer, project, moment)
                    low, high = _moving_bounds(
                        values, descriptor.width, descriptor.height,
                        descriptor.raster_scale, width / 2 + values["position_x"],
                        height / 2 + values["position_y"],
                    )
                    top = min(top, int(low) - 1)
                    bottom = max(bottom, int(high) + 2)
                    moment = round(moment + frame)
        safety = max(8, round(height * 0.02))
        top = max(0, top - safety)
        bottom = min(height, bottom + safety)
        if bottom - top < 2 or bottom - top > height * 0.8:
            return (0, 0, width, height)
        # Even sizes keep every encoder and chroma subsampling happy.
        top -= top % 2
        bottom += (bottom - top) % 2
        return (0, top, width, min(height, bottom) - top)

    def _render(
        self,
        project: Project,
        layers,
        title_cache: TitleTextureCache,
        ffmpeg: str,
        output: Path,
        key: str,
        band: tuple[int, int, int, int],
        cancel_event: threading.Event | None,
    ) -> int:
        """Stream the strip, frame by frame, straight into FFmpeg (V0.4.9.1).

        Before: one PNG per distinct image, written then decoded again by
        the concat demuxer — PNG compression was 50 % of the export
        preparation.  Now each distinct image is composed once (in parallel)
        and its raw pixels are piped for every frame that shows it; FFmpeg
        reads exactly one image per frame of the sequence grid, which is
        also the grid the player uses.
        """

        from bisect import bisect_left, bisect_right
        from collections import deque
        from math import ceil

        duration_us = max(0, int(project.timeline.duration_us))
        frame = _frame_us(project)
        frame_total = max(1, ceil(duration_us / frame))
        windows: dict[str, list[tuple[int, int]]] = {}
        for layer in layers:
            moving = animated_windows(layer, project)
            if moving:
                windows[layer.id] = moving
        ordered = sorted(layers, key=lambda layer: layer.timeline_start_us)
        starts = [layer.timeline_start_us for layer in ordered]
        longest = max((layer.duration_us for layer in ordered), default=0)

        # 1) What each frame shows (cheap: bisect on sorted layers).
        identities: list[tuple] = []
        jobs: dict[tuple, tuple] = {}
        for index in range(frame_total):
            moment = round(index * frame)
            low = bisect_left(starts, moment - longest)
            high = bisect_right(starts, moment)
            active = tuple(
                layer for layer in ordered[low:high]
                if layer.timeline_start_us <= moment < layer.timeline_end_us
            )
            moving_now = tuple(
                layer.id for layer in active
                if any(a <= moment < b for a, b in windows.get(layer.id, ()))
            )
            identity = tuple(
                f"{layer.id}@{moment}" if layer.id in moving_now else layer.id
                for layer in active
            )
            identities.append(identity)
            if identity not in jobs:
                jobs[identity] = (active, moment, moving_now)
        last_use = {identity: position for position, identity in enumerate(identities)}

        band_x, band_y, band_width, band_height = band
        blank = bytes(band_width * band_height * 4)

        def compose(identity, kind: str = "bytes"):
            if cancel_event is not None and cancel_event.is_set():
                raise SubtitleTrackRenderError("Pré-rendu des sous-titres annulé.")
            active, moment, moving_now = jobs[identity]
            if not active and kind == "bytes":
                return blank
            # Materialise only the textures used by this image (the shared
            # cache is bounded and prunes its oldest images).
            descriptors = {
                layer.id: title_cache.descriptor(layer, project.settings)
                for layer in active
            }
            return self._compose_frame(
                None,
                project.settings.width,
                project.settings.height,
                active,
                descriptors,
                band,
                moving={
                    layer.id: layer_values(layer, project, moment)
                    for layer in active if layer.id in moving_now
                },
                kind=kind,
            )

        with tempfile.TemporaryDirectory(prefix=f"subtitle-{key[:10]}-", dir=self.root, ignore_cleanup_errors=True) as directory:
            partial = Path(directory) / "subtitle-track.partial.mov"
            if self._encode_variable_rate(
                project, identities, compose, partial, band, frame_total, cancel_event
            ):
                self._band_path(output).write_text(
                    json.dumps(
                        {
                            "x": band_x, "y": band_y, "width": band_width,
                            "height": band_height,
                            "canvas": [project.settings.width, project.settings.height],
                        }
                    ),
                    encoding="utf-8",
                )
                partial.replace(output)
                return len(set(identities))
            fps = f"{project.settings.fps_numerator}/{project.settings.fps_denominator}"
            command = [
                ffmpeg, "-hide_banner", "-loglevel", "error", "-y",
                "-f", "rawvideo", "-pix_fmt", "bgra",
                "-s", f"{band_width}x{band_height}", "-framerate", fps,
                "-i", "-",
                "-frames:v", str(frame_total),
                "-an", "-c:v", "qtrle", "-pix_fmt", "argb", str(partial),
            ]
            process = subprocess.Popen(
                command,
                stdin=subprocess.PIPE,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.PIPE,
                creationflags=HIDDEN_PROCESS_FLAGS,
            )
            stderr_chunks: list[bytes] = []
            reader = threading.Thread(
                target=lambda: stderr_chunks.append(process.stderr.read() if process.stderr else b""),
                daemon=True,
            )
            reader.start()
            workers = max(1, min(4, (os.cpu_count() or 2) - 1))
            distinct = list(dict.fromkeys(identities))
            failed = None
            try:
                with ThreadPoolExecutor(max_workers=workers, thread_name_prefix="subtitle-frames") as pool:
                    pending: deque = deque()
                    submitted = 0
                    ready: dict[tuple, bytes] = {}
                    lookahead = workers * 2   # V0.18.12 : mémoire

                    def refill() -> None:
                        nonlocal submitted
                        while submitted < len(distinct) and len(pending) < lookahead:
                            identity = distinct[submitted]
                            pending.append((identity, pool.submit(compose, identity)))
                            submitted += 1

                    refill()
                    for position, identity in enumerate(identities):
                        if cancel_event is not None and cancel_event.is_set():
                            raise SubtitleTrackRenderError("Pré-rendu des sous-titres annulé.")
                        while identity not in ready:
                            done_identity, future = pending.popleft()
                            ready[done_identity] = future.result()
                            refill()
                        process.stdin.write(ready[identity])
                        if last_use[identity] == position:
                            del ready[identity]
            except (BrokenPipeError, OSError) as exc:
                failed = exc
            except BaseException:
                process.kill()
                process.wait()
                raise
            finally:
                try:
                    process.stdin.close()
                except OSError:
                    pass
            process.wait()
            reader.join(timeout=5)
            errors = b"".join(stderr_chunks).decode("utf-8", "replace")
            if failed is not None or process.returncode != 0 or not partial.is_file():
                raise SubtitleTrackRenderError(
                    "Impossible de pré-rendre la piste de sous-titres.\n"
                    + (errors[-1200:] or repr(failed))
                )
            # The strip position is written first: a track never exists
            # without the information needed to place it.
            self._band_path(output).write_text(
                json.dumps(
                    {
                        "x": band_x, "y": band_y, "width": band_width, "height": band_height,
                        "canvas": [project.settings.width, project.settings.height],
                    }
                ),
                encoding="utf-8",
            )
            partial.replace(output)
            return len(distinct)

    @staticmethod
    def _encode_variable_rate(
        project: Project,
        identities: list[tuple],
        compose,
        partial: Path,
        band: tuple[int, int, int, int],
        frame_total: int,
        cancel_event: threading.Event | None,
    ) -> bool:
        """Encode only the frames where the strip changes (PyAV, V0.4.9.1).

        A caption that stays 2 s on screen is one image instead of 60: the
        track is a variable-frame-rate QuickTime RLE file and the export's
        overlay simply keeps the last image until the next one.  Returns
        False when PyAV (installed with faster-whisper) is unavailable, so
        the constant-rate pipe is used instead.
        """

        try:
            import av
            import numpy as np
            from fractions import Fraction
        except ImportError:
            return False
        if "qtrle" not in getattr(av, "codecs_available", ()):
            return False
        _x, _y, width, height = band
        workers = max(1, min(4, (os.cpu_count() or 2) - 1))
        changes = [
            position for position, identity in enumerate(identities)
            if position == 0 or identity != identities[position - 1]
        ]
        if changes[-1] != frame_total - 1:
            changes.append(frame_total - 1)  # closes the last image's duration
        container = av.open(str(partial), mode="w", format="mov")
        try:
            stream = container.add_stream(
                "qtrle",
                rate=Fraction(project.settings.fps_numerator, project.settings.fps_denominator),
            )
            stream.width, stream.height = width, height
            stream.pix_fmt = "argb"
            time_base = Fraction(project.settings.fps_denominator, project.settings.fps_numerator)
            stream.codec_context.time_base = time_base
            # Une image = toile + copies pendant la conversion : ~3 fois sa taille.
            frame_cost = width * height * 4 * 3
            held: dict[tuple, int] = {}
            with ThreadPoolExecutor(max_workers=workers, thread_name_prefix="subtitle-frames") as pool:
                futures = {}
                lookahead = workers * 2
                order = list(dict.fromkeys(identities[position] for position in changes))
                submitted = 0

                def submit(identity, *, wait: bool) -> bool:
                    taken = FRAME_BUDGET.take(frame_cost, wait=wait)
                    if not taken:
                        return False
                    held[identity] = held.get(identity, 0) + taken
                    futures[identity] = pool.submit(compose, identity, "av")
                    return True

                def release(identity) -> None:
                    FRAME_BUDGET.give(held.pop(identity, 0))

                def refill() -> None:
                    nonlocal submitted
                    while submitted < len(order) and len(futures) < lookahead:
                        # Rien en attente ici : on attend le budget (sinon blocage).
                        if not submit(order[submitted], wait=not futures):
                            break
                        submitted += 1

                try:
                    refill()
                    cache: dict[tuple, object] = {}
                    for position in changes:
                        if cancel_event is not None and cancel_event.is_set():
                            raise SubtitleTrackRenderError("Pré-rendu des sous-titres annulé.")
                        identity = identities[position]
                        if identity not in cache:
                            for old in list(cache):
                                release(old)
                            cache.clear()  # identities do not come back later
                            if identity not in futures:
                                submit(identity, wait=True)
                            cache[identity] = futures.pop(identity).result()
                            refill()
                        frame = cache[identity]
                        frame.pts = position
                        frame.time_base = time_base
                        for packet in stream.encode(frame):
                            container.mux(packet)
                finally:
                    for future in futures.values():
                        future.cancel()
                    for identity in list(held):
                        release(identity)
            for packet in stream.encode():
                container.mux(packet)
        finally:
            container.close()
        return partial.is_file() and partial.stat().st_size > 0

    @staticmethod
    def _compose_frame(
        path: Path | None,
        width: int,
        height: int,
        layers,
        descriptors,
        band: tuple[int, int, int, int] | None = None,
        moving: dict[str, dict[str, float]] | None = None,
        kind: str = "bytes",
    ):
        try:
            from PySide6.QtCore import QPoint
            from PySide6.QtGui import QImage, QPainter
        except ImportError as exc:
            raise SubtitleTrackRenderError(
                "Le compositeur Qt requis pour la piste de sous-titres est absent."
            ) from exc

        band_x, band_y, band_width, band_height = band or (0, 0, width, height)
        canvas = QImage(band_width, band_height, QImage.Format.Format_ARGB32_Premultiplied)
        if canvas.isNull():
            raise SubtitleTrackRenderError("Surface de sous-titres invalide.")
        canvas.fill(0)
        painter = QPainter(canvas)
        painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform, True)
        try:
            for layer in layers:
                descriptor = descriptors[layer.id]
                texture = QImage(str(descriptor.path))
                if texture.isNull():
                    raise SubtitleTrackRenderError(
                        f"Texture de sous-titre illisible : {descriptor.path.name}"
                    )
                values = (moving or {}).get(layer.id)
                if values is not None:
                    center_x = width / 2 + values["position_x"]
                    center_y = height / 2 + values["position_y"]
                    low, high = _moving_bounds(
                        values, descriptor.width, descriptor.height,
                        descriptor.raster_scale, center_x, center_y,
                    )
                    if band is not None and band_height < height and (
                        low < band_y - 1 or high > band_y + band_height + 1
                    ):
                        raise _BandOverflow()
                    draw_title_texture(
                        painter, texture, descriptor.width, descriptor.height,
                        descriptor.raster_scale, values,
                        center_x - band_x, center_y - band_y,
                    )
                    continue
                if descriptor.raster_scale > 1.0001:
                    # Texture rasterised larger for a zoom animation: draw it
                    # at its real size, like the player.
                    draw_title_texture(
                        painter, texture, descriptor.width, descriptor.height,
                        descriptor.raster_scale,
                        _static_values(layer),
                        width / 2 + layer.position_x - band_x,
                        height / 2 + layer.position_y - band_y,
                    )
                    continue
                x = round((width - descriptor.width) / 2 + layer.position_x)
                y = round((height - descriptor.height) / 2 + layer.position_y)
                if band is not None and band_height < height and (
                    y < band_y or y + descriptor.height > band_y + band_height
                ):
                    raise _BandOverflow()
                painter.drawImage(QPoint(x - band_x, y - band_y), texture)
        finally:
            painter.end()
        if path is None:
            # Straight-alpha BGRA, the layout FFmpeg's « bgra » expects.
            straight = canvas.convertToFormat(QImage.Format.Format_ARGB32)
            if kind == "av":
                # Converted to an encoder-ready frame inside the worker, while
                # the QImage memory is alive (no extra copy, runs in parallel).
                import av
                import numpy as np

                pixels = np.frombuffer(straight.constBits(), np.uint8).reshape(
                    band_height, straight.bytesPerLine()
                )[:, : band_width * 4].reshape(band_height, band_width, 4)
                return av.VideoFrame.from_ndarray(pixels, format="bgra").reformat(format="argb")
            stride = straight.bytesPerLine()
            data = bytes(straight.constBits())
            row = band_width * 4
            if stride == row:
                return data[: row * band_height]
            return b"".join(data[y * stride: y * stride + row] for y in range(band_height))
        if not canvas.save(str(path), "PNG", 85):  # temp file: speed over size
            raise SubtitleTrackRenderError("Écriture du calque de sous-titres impossible.")
        return b""


def _static_values(layer) -> dict[str, float]:
    return {
        "position_x": layer.position_x, "position_y": layer.position_y,
        "scale_percent": layer.scale_percent, "scale_x_percent": layer.scale_x_percent,
        "scale_y_percent": layer.scale_y_percent, "rotation_degrees": layer.rotation_degrees,
        "opacity_percent": layer.opacity_percent, "crop_left_percent": 0.0,
        "crop_right_percent": 0.0, "directional_blur_px": 0.0,
        "directional_blur_angle_degrees": 0.0,
    }


__all__ = [
    "SubtitleTrackRenderError",
    "SubtitleTrackVideoCache",
    "animated_windows",
    "draw_title_texture",
]
