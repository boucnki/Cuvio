from __future__ import annotations

"""Vectorized executor for the creative transition graph.

NumPy performs the bulk operations in native code. When OpenCV is available,
warps, remaps and blur use its C++ implementation (and its active OpenCL path).
"""

from collections import OrderedDict
from dataclasses import dataclass, field
import hashlib
import threading
from math import cos, pi, sin
from typing import Any, Mapping

from .compositor import (
    CompositorCapabilities,
    TransitionCompositor,
    _smootherstep,
    _validate_frames,
)
from .program import TransitionNode, TransitionProgram


@dataclass(frozen=True, slots=True)
class RgbaAsset:
    width: int
    height: int
    rgba: bytes
    identity: str = field(init=False, repr=False, compare=False, default="")

    def __post_init__(self) -> None:
        self.validate()
        digest = hashlib.sha256()
        digest.update(int(self.width).to_bytes(4, "little", signed=False))
        digest.update(int(self.height).to_bytes(4, "little", signed=False))
        digest.update(self.rgba)
        object.__setattr__(self, "identity", digest.hexdigest())

    def validate(self) -> None:
        if self.width <= 0 or self.height <= 0:
            raise ValueError("Dimensions de sprite invalides.")
        if len(self.rgba) != self.width * self.height * 4:
            raise ValueError("Données RGBA du sprite invalides.")


class CreativeGraphCompositor(TransitionCompositor):
    """Execute every graph node with deterministic frame-local state."""

    def __init__(self, primitive_backend: TransitionCompositor | None = None) -> None:
        import numpy as np

        self._np = np
        self._primitive_backend = primitive_backend
        self._cv2 = getattr(primitive_backend, "_cv2", None)
        # If one native program fails, keep that exact program on the
        # deterministic safety backend for its remaining frames. Alternating
        # C++ and NumPy frame-by-frame can otherwise create a visible one-frame
        # jump even though both renderers are valid.
        self._native_failed_programs: set[str] = set()
        # Coordinate grids are immutable and reused by many fallback nodes.
        # Cache only preview-sized grids to cap resident memory (~4 MiB per
        # 960x540 pair) while avoiding repeated np.mgrid allocations.
        self._grid_cache: OrderedDict[tuple[int, int], tuple[Any, Any]] = OrderedDict()
        self._grid_cache_lock = threading.RLock()
        self._grid_cache_max_entries = 4
        self._grid_cache_max_pixels = 960 * 540

    def _coordinate_grid(self, height: int, width: int):
        key = (int(height), int(width))
        if key[0] <= 0 or key[1] <= 0:
            raise ValueError("Dimensions de grille invalides.")
        if key[0] * key[1] > self._grid_cache_max_pixels:
            return self._np.mgrid[0:key[0], 0:key[1]].astype(self._np.float32)
        with self._grid_cache_lock:
            cached = self._grid_cache.get(key)
            if cached is not None:
                self._grid_cache.move_to_end(key)
                return cached
        yy, xx = self._np.mgrid[0:key[0], 0:key[1]].astype(self._np.float32)
        yy.setflags(write=False)
        xx.setflags(write=False)
        with self._grid_cache_lock:
            self._grid_cache[key] = (yy, xx)
            self._grid_cache.move_to_end(key)
            while len(self._grid_cache) > self._grid_cache_max_entries:
                self._grid_cache.popitem(last=False)
        return yy, xx

    def alpha_over(self, base: bytes, overlay: bytes, width: int, height: int) -> bytes:
        native = self._primitive_backend
        if native is not None:
            method = getattr(native, "alpha_over", None)
            if callable(method):
                return method(base, overlay, width, height)
        np = self._np
        shape = (int(height), int(width), 4)
        a = np.frombuffer(base, dtype=np.uint8).reshape(shape).astype(np.float32)
        b = np.frombuffer(overlay, dtype=np.uint8).reshape(shape).astype(np.float32)
        sa = b[..., 3:4] / 255.0
        da = a[..., 3:4] / 255.0
        oa = sa + da * (1.0 - sa)
        rgb = np.where(
            oa > 1e-8,
            (b[..., :3] * sa + a[..., :3] * da * (1.0 - sa)) / np.maximum(oa, 1e-8),
            0.0,
        )
        out = np.concatenate((rgb, oa * 255.0), axis=2)
        return np.clip(out + 0.5, 0, 255).astype(np.uint8).tobytes()

    @property
    def capabilities(self) -> CompositorCapabilities:
        primitive = (
            self._primitive_backend.capabilities
            if self._primitive_backend is not None
            else None
        )
        native_graph = bool(primitive and getattr(self._primitive_backend, "supports_creative_graph", False))
        return CompositorCapabilities(
            backend=(f"creative_graph_cpp+{primitive.backend}" if native_graph else f"creative_graph_numpy+{primitive.backend}" if primitive else "creative_graph_numpy"),
            native=bool(primitive and primitive.native),
            gpu=bool(primitive and primitive.gpu),
            offscreen=True,
            deterministic=True,
            abi_version=(primitive.abi_version if native_graph and primitive else (primitive.abi_version if primitive else 2)),
            gpu_scope=(primitive.gpu_scope if native_graph and primitive else "primitive_only" if primitive and primitive.gpu else "none"),
            detail=(
                f"graphe créatif C++ ABI {primitive.abi_version}; {primitive.detail}"
                if native_graph and primitive else
                f"NumPy {self._np.__version__}; primitives {primitive.detail}"
                if primitive else f"NumPy {self._np.__version__}"
            ),
        )

    def render(
        self,
        program: TransitionProgram,
        frame_a: bytes,
        frame_b: bytes,
        progress: float,
        *,
        assets: dict[str, Any] | None = None,
    ) -> bytes:
        _validate_frames(program, frame_a, frame_b)
        p = max(0.0, min(1.0, float(progress)))
        if p <= 0.0:
            return bytes(frame_a)
        if p >= 1.0:
            return bytes(frame_b)
        if not program.uses_creative_graph and self._primitive_backend is not None:
            return self._primitive_backend.render(
                program, frame_a, frame_b, p, assets=assets
            )
        if (
            self._primitive_backend is not None
            and getattr(self._primitive_backend, "supports_creative_graph", False)
            and program.fingerprint not in self._native_failed_programs
        ):
            try:
                return self._render_native_graph(program, frame_a, frame_b, p, assets or {})
            except (RuntimeError, ValueError, OSError, MemoryError):
                # The C++ graph is the primary executor. A malformed package or a
                # native allocation/driver failure remains isolated and pins
                # this exact program to the deterministic NumPy/OpenCV safety
                # path for subsequent frames instead of oscillating back and
                # forth between renderers.
                self._native_failed_programs.add(program.fingerprint)
        np = self._np
        shape = (program.height, program.width, 4)
        values: dict[str, Any] = {}
        for node in program.nodes:
            inputs = [values[name] for name in node.inputs]
            if node.kind == "source_a":
                value = np.frombuffer(frame_a, dtype=np.uint8).reshape(shape)
            elif node.kind == "source_b":
                value = np.frombuffer(frame_b, dtype=np.uint8).reshape(shape)
            elif node.kind == "solid_layer":
                value = self._solid(program, node)
            elif node.kind == "procedural_mask":
                value = self._mask(program, node, p)
            elif node.kind in {"blend", "layer"}:
                value = self._blend(node, inputs, p)
            elif node.kind == "lens_blur":
                value = self._blur(inputs[0], self._animated(node, "radius", p, 12.0))
            elif node.kind == "motion_blur":
                value = self._motion_blur(program, inputs[0], node, p)
            elif node.kind == "transform":
                value = self._transform(program, inputs[0], node, p)
            elif node.kind == "deformation":
                value = self._deform(program, inputs[0], node, p)
            elif node.kind == "shader":
                value = self._shader(inputs[0], node, p)
            elif node.kind == "color_grade":
                value = self._color_grade(inputs[0], node, p)
            elif node.kind == "light_gradient":
                value = self._light_gradient(program, node, p)
            elif node.kind == "sprite":
                value = self._sprite(program, inputs[0], node, p, assets or {})
            elif node.kind == "particles":
                value = self._particles(program, inputs[0], node, p)
            elif node.kind == "output":
                value = inputs[0]
            else:
                raise ValueError(f"Nœud créatif non exécutable : {node.kind}")
            values[node.id] = value
        output = values[program.output_node]
        if getattr(output, "ndim", 0) != 3 or output.shape[2] != 4:
            raise ValueError("La sortie du graphe créatif n'est pas une image RGBA.")
        if output.dtype == np.uint8:
            return output.tobytes()
        return np.clip(output, 0, 255).astype(np.uint8).tobytes()


    def _render_native_graph(
        self, program: TransitionProgram, frame_a: bytes, frame_b: bytes,
        progress: float, assets: Mapping[str, Any],
    ) -> bytes:
        native = self._primitive_backend
        if native is None:
            raise RuntimeError("Compositeur natif absent.")
        buffer_mode = getattr(type(native), "graph_buffer_mode", None)
        if callable(buffer_mode):
            with native.graph_buffer_mode():
                return self._render_native_graph_buffered(program, frame_a, frame_b, progress, assets)
        return self._render_native_graph_buffered(program, frame_a, frame_b, progress, assets)

    def _render_native_graph_buffered(
        self, program: TransitionProgram, frame_a: bytes, frame_b: bytes,
        progress: float, assets: Mapping[str, Any],
    ) -> bytes:
        native = self._primitive_backend
        if native is None:
            raise RuntimeError("Compositeur natif absent.")
        values: dict[str, Any] = {}
        pixel_count = program.width * program.height
        for node in program.nodes:
            inputs = [values[name] for name in node.inputs]
            if node.kind == "source_a":
                value = bytes(frame_a)
            elif node.kind == "source_b":
                value = bytes(frame_b)
            elif node.kind == "solid_layer":
                value = native.solid(program.width, program.height, _parse_color(node.parameters.get("color", "#000000")))
            elif node.kind == "procedural_mask":
                value = native.mask(program, node, progress)
            elif node.kind in {"blend", "layer"}:
                if len(inputs) < 2:
                    raise ValueError("Un nœud de fusion exige deux calques.")
                if len(inputs) > 2:
                    mask = inputs[2]
                else:
                    opacity = max(0.0, min(1.0, self._animated(node, "opacity", progress, _smootherstep(progress))))
                    mask = bytes([round(opacity * 255.0)]) * pixel_count
                mode = str(node.parameters.get("mode", node.parameters.get("blend_mode", "normal")))
                value = native.blend_frames(inputs[0], inputs[1], mask, program.width, program.height, mode=mode)
            elif node.kind == "lens_blur":
                radius = round(self._animated(node, "radius", progress, 12.0))
                value = inputs[0] if radius <= 0 else native.blur_frame(
                    inputs[0], program.width, program.height, radius
                )
            elif node.kind == "motion_blur":
                amount = max(0.0, self._animated(node, "amount", progress, 0.0))
                value = inputs[0] if amount <= 0.0001 else native.motion_blur(
                    inputs[0], program, node, progress
                )
            elif node.kind == "transform":
                value = inputs[0] if self._transform_is_neutral(program, node, progress) else native.transform(
                    inputs[0], program, node, progress
                )
            elif node.kind == "deformation":
                value = native.deform(inputs[0], program, node, progress)
            elif node.kind == "shader":
                amount = max(0.0, self._animated(node, "amount", progress, 0.5))
                value = inputs[0] if amount <= 0.0001 else native.shader(
                    inputs[0], program.width, program.height, node, progress
                )
            elif node.kind == "color_grade":
                value = inputs[0] if self._color_grade_is_neutral(node, progress) else native.color_grade(
                    inputs[0], program, node, progress
                )
            elif node.kind == "light_gradient":
                value = native.light_gradient(program, node, progress)
            elif node.kind == "sprite":
                asset = assets.get(str(node.parameters.get("asset", "")))
                opacity = self._sprite_opacity(node, progress)
                value = inputs[0] if asset is None or opacity <= 0.0001 else native.sprite(
                    inputs[0], program, node, progress, asset
                )
            elif node.kind == "particles":
                value = native.particles(inputs[0], program, node, progress)
            elif node.kind == "output":
                value = inputs[0]
            else:
                raise ValueError(f"Nœud créatif natif inconnu : {node.kind}")
            expected = pixel_count if node.kind == "procedural_mask" else pixel_count * 4
            if len(value) != expected:
                raise RuntimeError(f"Sortie native invalide pour {node.id}: {len(value)} octets.")
            values[node.id] = value
        result = values[program.output_node]
        if len(result) != pixel_count * 4:
            raise RuntimeError("Sortie native du graphe invalide.")
        return bytes(result)

    def _transform_is_neutral(
        self, program: TransitionProgram, node: TransitionNode, progress: float
    ) -> bool:
        angle = self._animated(node, "rotation", progress, 0.0)
        scale = self._animated(node, "scale", progress, 1.0)
        x = self._animated(node, "x", progress, 0.0)
        y = self._animated(node, "y", progress, 0.0)
        distance = self._animated(node, "distance", progress, 0.0)
        motion_strength = self._animated(node, "motion_strength", progress, 1.0)
        shake = self._animated(node, "shake", progress, 0.0)
        return (
            abs(angle) <= 1e-6 and abs(scale - 1.0) <= 1e-6
            and abs(x) <= 1e-6 and abs(y) <= 1e-6
            and abs(distance * motion_strength) <= 1e-6 and abs(shake) <= 1e-6
        )

    def _color_grade_is_neutral(self, node: TransitionNode, progress: float) -> bool:
        return (
            abs(self._animated(node, "exposure", progress, 0.0)) <= 1e-6
            and abs(self._animated(node, "temperature", progress, 0.0)) <= 1e-6
            and abs(self._animated(node, "tint", progress, 0.0)) <= 1e-6
            and abs(self._animated(node, "saturation", progress, 1.0) - 1.0) <= 1e-6
            and abs(self._animated(node, "contrast", progress, 1.0) - 1.0) <= 1e-6
        )

    def _sprite_opacity(self, node: TransitionNode, progress: float) -> float:
        if str(node.parameters.get("motion", "")) == "mouse_bite":
            p = max(0.0, min(1.0, float(progress)))
            return min(1.0, max(0.0, min(p / 0.06, (1.0 - p) / 0.06)))
        return max(0.0, min(1.0, self._animated(node, "opacity", progress, 1.0)))

    def _animated(
        self, node: TransitionNode, name: str, progress: float, default: float
    ) -> float:
        value = node.parameters.get(name, default)
        easing: Any = "smooth"
        strength = 1.70158
        if isinstance(value, Mapping) and "values" in value:
            easing = value.get("easing", "smooth")
            strength = float(value.get("strength", strength))
            speed = max(0.1, min(4.0, float(value.get("speed", 1.0))))
            progress = max(0.0, min(1.0, 0.5 + (float(progress) - 0.5) * speed))
            value = value.get("values", ())
        if not isinstance(value, (list, tuple)):
            return float(value)
        points = [float(item) for item in value]
        if not points:
            return float(default)
        if len(points) == 1:
            return points[0]
        position = progress * (len(points) - 1)
        index = min(len(points) - 2, int(position))
        local = position - index
        curve = easing[index] if isinstance(easing, (list, tuple)) and index < len(easing) else easing
        curved = self._curve_progress(local, str(curve), strength)
        return points[index] + (points[index + 1] - points[index]) * curved

    @staticmethod
    def _curve_progress(progress: float, easing: str, strength: float = 1.70158) -> float:
        p = max(0.0, min(1.0, float(progress)))
        if easing == "linear":
            return p
        if easing == "ease_in":
            return p * p
        if easing == "ease_out":
            return 1.0 - (1.0 - p) * (1.0 - p)
        if easing in {"overshoot", "back"}:
            c1 = max(0.0, min(4.0, float(strength)))
            c3 = c1 + 1.0
            q = p - 1.0
            return 1.0 + c3 * q * q * q + c1 * q * q
        if easing == "bounce":
            n1, d1 = 7.5625, 2.75
            if p < 1.0 / d1:
                return n1 * p * p
            if p < 2.0 / d1:
                q = p - 1.5 / d1
                return n1 * q * q + 0.75
            if p < 2.5 / d1:
                q = p - 2.25 / d1
                return n1 * q * q + 0.9375
            q = p - 2.625 / d1
            return n1 * q * q + 0.984375
        return _smootherstep(p)

    def _solid(self, program: TransitionProgram, node: TransitionNode):
        np = self._np
        color = _parse_color(node.parameters.get("color", "#000000"))
        frame = np.empty((program.height, program.width, 4), dtype=np.uint8)
        frame[:] = color
        return frame

    def _mask(self, program: TransitionProgram, node: TransitionNode, progress: float):
        """Reference/vectorized implementation of the ABI 3/4 mask kernels.

        V0.4.5.22 deliberately mirrors the native formulas here.  If the DLL
        or GPU path fails for one frame, the safety renderer must not switch to
        a visibly different transition shape.
        """

        np = self._np
        height, width = program.height, program.width
        y, x = self._coordinate_grid(height, width)
        xn = (x + 0.5) / width
        yn = (y + 0.5) / height
        generator = str(node.parameters.get("generator", "linear"))
        if "softness_percent" in node.parameters:
            softness = max(0.0, min(100.0, float(node.parameters.get("softness_percent", 10.0))))
            feather = max(0.001, 0.01 + softness / 100.0 * 0.16)
        else:
            feather = max(0.001, float(node.parameters.get("feather", 0.04)))

        if generator in {"circle", "iris"}:
            if "center_x_percent" in node.parameters:
                center_x = max(0.0, min(1.0, float(node.parameters.get("center_x_percent", 50.0)) / 100.0))
                center_y = max(0.0, min(1.0, float(node.parameters.get("center_y_percent", 50.0)) / 100.0))
            else:
                center_x = self._animated(node, "center_x", progress, 0.5)
                center_y = self._animated(node, "center_y", progress, 0.5)
            dx, dy = xn - center_x, yn - center_y
            if generator == "iris":
                # Same six-blade aperture metric as cutdeck_mask_iris().
                ax, ay = np.abs(dx), np.abs(dy)
                metric = np.maximum(ax, 0.5 * ax + 0.86602540378 * ay)
                radius = progress * 0.88
                return np.clip((radius - metric) / feather + 0.5, 0.0, 1.0)
            radius = self._animated(node, "radius", progress, progress * 0.82)
            distance = np.sqrt(dx * dx + dy * dy)
            return np.clip((radius - distance) / feather + 0.5, 0.0, 1.0)

        if generator == "mouse_bites":
            # Faithful counterpart of the historical Studio transition: a
            # chain of organic circular bites following the mouse, not a
            # ragged linear wipe.  Keep this path deterministic so a native
            # fallback never changes the animation halfway through.
            result = np.zeros((height, width), dtype=np.float32)
            minwh = float(min(width, height))
            diagonal = float((width * width + height * height) ** 0.5)
            finish = max(0.0, min(1.0, (progress - 0.68) / 0.32))
            mouse_seed = int(program.random_seed) ^ 0x4D4F5553
            for index in range(13):
                phase = index / 12.0
                activation = 0.04 + phase * 0.66
                local = max(0.0, min(1.0, (progress - activation) / 0.105))
                r0 = _hash32(mouse_seed ^ (index * 0x9E3779B9))
                r1 = _hash32(r0 ^ 0xA511E9B3)
                jitter = ((r0 & 0xFFFF) / 65535.0 - 0.5) * 0.08
                cx = width * (1.02 - 0.94 * phase)
                cy = height * (0.50 + 0.16 * sin(phase * 4.2 * pi) + jitter)
                base = minwh * (0.095 + 0.035 * ((r1 & 0xFFFF) / 65535.0))
                expansion = diagonal * (0.70 + 0.08 * (((r1 >> 16) & 0xFFFF) / 65535.0))
                radius = base * local + expansion * finish * finish
                dist = np.sqrt((x + 0.5 - cx) ** 2 + (y + 0.5 - cy) ** 2)
                result = np.maximum(result, np.clip((radius - dist) / max(1.0, minwh * 0.018) + 0.5, 0.0, 1.0))
            return result

        direction = str(node.parameters.get("direction", "right"))
        coordinate = {"left": 1.0 - xn, "right": xn, "up": 1.0 - yn, "down": yn}.get(direction, xn)

        if generator == "bands":
            complexity = max(3, min(32, int(node.parameters.get("complexity", 8))))
            stagger = max(0.0, min(0.95, float(node.parameters.get("stagger_percent", 38.0)) / 100.0))
            cross = yn if direction in {"left", "right"} else xn
            band = np.clip((cross * complexity).astype(np.int32), 0, complexity - 1)
            phase = (band % 3).astype(np.float32) / 2.0
            local_progress = np.clip(
                progress * (1.0 + stagger * 0.35) - phase * stagger * 0.35,
                0.0,
                1.0,
            )
            return np.clip((local_progress - coordinate) / feather + 0.5, 0.0, 1.0)

        if generator == "bites":
            complexity = max(4, min(18, int(node.parameters.get("complexity", 8))))
            intensity = max(0.1, min(1.0, float(node.parameters.get("intensity_percent", 72.0)) / 100.0))
            finish_at = max(0.50, min(0.88, float(node.parameters.get("finish_at", 0.72))))
            softness = max(0.0, min(100.0, float(node.parameters.get("softness_percent", 12.0))))
            bite_feather = max(1.0, min(width, height) * (0.002 + 0.045 * softness / 100.0))
            diagonal = float((width * width + height * height) ** 0.5)
            finish = max(0.0, min(1.0, (progress - finish_at) / max(1e-6, 1.0 - finish_at)))
            expansion = diagonal * 0.74 * finish * finish
            result = np.zeros((height, width), dtype=np.float32)
            direction = str(node.parameters.get("direction", "left"))
            for index in range(complexity):
                phase = index / max(1, complexity - 1)
                activation = phase * finish_at * 0.82
                along = 0.08 + 0.82 * phase
                r0 = _hash32(int(program.random_seed) ^ (index * 0x9E3779B9) ^ 0xB17E5)
                r1 = _hash32(r0 ^ 0xA511E9B3)
                across = 0.08 + 0.84 * ((r0 & 0xFFFF) / 65535.0)
                if direction == "left":
                    cx, cy = width * along, height * across
                elif direction == "right":
                    cx, cy = width * (1.0 - along), height * across
                elif direction == "up":
                    cx, cy = width * across, height * along
                else:
                    cx, cy = width * across, height * (1.0 - along)
                local = max(0.0, min(1.0, (progress - activation) / max(0.08, finish_at - activation)))
                base = min(width, height) * (0.055 + 0.075 * ((r1 & 0xFFFF) / 65535.0)) * (0.65 + 0.75 * intensity)
                radius = max(base * local, expansion)
                dist = np.sqrt((x + 0.5 - cx) ** 2 + (y + 0.5 - cy) ** 2)
                result = np.maximum(result, np.clip((radius - dist) / bite_feather + 0.5, 0.0, 1.0))
            return result

        if generator == "noise":
            threshold = self._animated(node, "threshold", progress, progress)
            octaves = max(1, min(6, int(node.parameters.get("octaves", 3))))
            noise = self._noise(width, height, octaves, program.random_seed)
            return np.clip((threshold - noise) / feather + 0.5, 0.0, 1.0)

        if generator == "sectors":
            sectors = max(2, min(64, int(node.parameters.get("sectors", 12))))
            stagger = max(0.0, min(0.9, float(node.parameters.get("stagger", 0.35))))
            center_x = self._animated(node, "center_x", progress, 0.5)
            center_y = self._animated(node, "center_y", progress, 0.5)
            rotation = max(-1440.0, min(1440.0, self._animated(node, "rotation", progress, 0.0))) * pi / 180.0
            dx, dy = xn - center_x, yn - center_y
            angles = np.mod(np.arctan2(dy, dx) + rotation, 2.0 * pi)
            sector = np.minimum(sectors - 1, (angles / (2.0 * pi) * sectors).astype(np.int32))
            rank = np.where((sector & 1) != 0, sectors - 1 - sector // 2, sector // 2)
            phase = rank.astype(np.float32) / max(1, sectors - 1)
            local = np.clip((progress - phase * stagger) / max(0.001, 1.0 - stagger), 0.0, 1.0)
            radius = np.sqrt(dx * dx + dy * dy)
            max_radius = ((max(center_x, 1.0 - center_x) ** 2 + max(center_y, 1.0 - center_y) ** 2) ** 0.5)
            reveal = local * (max_radius + feather) - feather * 0.5
            return np.clip((reveal - radius) / feather + 0.5, 0.0, 1.0)

        if generator == "tiles":
            columns = max(1, min(32, int(node.parameters.get("columns", 6))))
            rows = max(1, min(32, int(node.parameters.get("rows", 4))))
            stagger = max(0.0, min(0.9, float(node.parameters.get("stagger", 0.35))))
            gx, gy = xn * columns, yn * rows
            tx = np.clip(gx.astype(np.int32), 0, columns - 1)
            ty = np.clip(gy.astype(np.int32), 0, rows - 1)
            index = ty * columns + tx
            total = columns * rows
            order = str(node.parameters.get("order", "sequential"))
            if order == "checker":
                rank = ((tx + ty) & 1) * (total // 2) + index // 2
            elif order == "random":
                rank = self._hash32(index.astype(np.uint32) ^ np.uint32(program.random_seed)) % np.uint32(total)
            else:
                rank = index
            phase = rank.astype(np.float32) / max(1, total - 1)
            local = np.clip((progress - phase * stagger) / max(0.001, 1.0 - stagger), 0.0, 1.0)
            metric = np.maximum(np.abs(np.mod(gx, 1.0) - 0.5), np.abs(np.mod(gy, 1.0) - 0.5)) * 2.0
            reveal = local * (1.0 + feather) - feather * 0.5
            return np.clip((reveal - metric) / feather + 0.5, 0.0, 1.0)

        if generator == "luma_noise":
            octaves = max(1, min(6, int(node.parameters.get("octaves", 4))))
            contrast = max(0.1, min(4.0, float(node.parameters.get("contrast", 1.4))))
            noise = self._luma_noise(width, height, octaves, program.random_seed)
            noise = np.clip((noise - 0.5) * contrast + 0.5, 0.0, 1.0)
            if bool(node.parameters.get("invert", False)):
                noise = 1.0 - noise
            return np.clip((progress - noise) / feather + 0.5, 0.0, 1.0)

        if generator == "film_luma":
            scale = max(0.5, min(12.0, float(node.parameters.get("scale", 3.0))))
            contrast = max(0.1, min(4.0, float(node.parameters.get("contrast", 1.4))))
            phase = (program.random_seed & 2047) / 2047.0 * 2.0 * pi
            frequency = scale * pi
            noise = (
                0.5
                + 0.18 * np.sin(xn * frequency + 0.75 * np.sin(yn * frequency * 0.70 + phase))
                + 0.14 * np.sin(yn * frequency * 1.47 - phase * 0.60)
                + 0.10 * np.sin((xn + yn) * frequency * 2.13 + phase * 1.30)
                + 0.06 * np.sin((xn - yn) * frequency * 3.71 - phase * 0.35)
            )
            noise = np.clip((noise - 0.5) * contrast + 0.5, 0.0, 1.0)
            if bool(node.parameters.get("invert", False)):
                noise = 1.0 - noise
            return np.clip((progress - noise) / feather + 0.5, 0.0, 1.0)

        if generator == "split_half":
            phase = _smootherstep(progress)
            if str(node.parameters.get("side", "left")) == "left":
                boundary = 0.5 * (1.0 - phase)
                return np.clip((boundary - xn) / feather + 0.5, 0.0, 1.0)
            boundary = 0.5 * (1.0 + phase)
            return np.clip((xn - boundary) / feather + 0.5, 0.0, 1.0)

        if generator == "radial_wipe":
            center_x = self._animated(node, "center_x", progress, 0.5)
            center_y = self._animated(node, "center_y", progress, 0.5)
            rotation = self._animated(node, "rotation", progress, -90.0) * pi / 180.0
            angle = np.mod(np.arctan2(yn - center_y, xn - center_x) - rotation, 2.0 * pi) / (2.0 * pi)
            if not bool(node.parameters.get("clockwise", True)):
                angle = np.mod(-angle, 1.0)
            return np.clip((progress - angle) / feather + 0.5, 0.0, 1.0)

        if generator == "panel_flip":
            panels = max(2, min(24, int(node.parameters.get("panels", 6))))
            stagger = max(0.0, min(0.85, float(node.parameters.get("stagger", 0.35))))
            panel = np.clip((xn * panels).astype(np.int32), 0, panels - 1)
            rank = panels - 1 - panel if bool(node.parameters.get("reverse", False)) else panel
            phase = rank.astype(np.float32) / max(1, panels - 1)
            local = np.clip((progress - phase * stagger) / max(0.001, 1.0 - stagger), 0.0, 1.0)
            metric = np.abs(np.mod(xn * panels, 1.0) - 0.5) * 2.0
            return np.clip((local - metric) / feather + 0.5, 0.0, 1.0)

        if generator == "diagonal":
            bands = max(2, min(24, int(node.parameters.get("bands", 7))))
            stagger = max(0.0, min(0.85, float(node.parameters.get("stagger", 0.35))))
            if str(node.parameters.get("slope", "slash")) == "backslash":
                sweep, stripe = (xn + (1.0 - yn)) * 0.5, (xn + yn) * 0.5
            else:
                sweep, stripe = (xn + yn) * 0.5, (xn - yn + 1.0) * 0.5
            band = np.clip((stripe * bands).astype(np.int32), 0, bands - 1)
            phase = band.astype(np.float32) / max(1, bands - 1)
            local = np.clip((progress - phase * stagger) / max(0.001, 1.0 - stagger), 0.0, 1.0)
            return np.clip((local - sweep) / feather + 0.5, 0.0, 1.0)

        return np.clip((progress - coordinate) / feather + 0.5, 0.0, 1.0)

    def _hash32(self, value):
        np = self._np
        value = value.astype(np.uint32, copy=False)
        value ^= value >> np.uint32(16)
        value *= np.uint32(0x7FEB352D)
        value ^= value >> np.uint32(15)
        value *= np.uint32(0x846CA68B)
        value ^= value >> np.uint32(16)
        return value

    def _noise(self, width: int, height: int, octaves: int, seed: int):
        # Exact vectorized counterpart of cutdeck_mask_noise().
        np = self._np
        yy, xx = np.mgrid[0:height, 0:width].astype(np.uint32)
        result = np.zeros((height, width), dtype=np.float32)
        weight = 0.0
        amplitude = 1.0
        scale = 1
        for octave in range(max(1, min(6, int(octaves)))):
            sx = xx // np.uint32(scale)
            sy = yy // np.uint32(scale)
            value = (
                sx * np.uint32(0x1F123BB5)
                ^ sy * np.uint32(0x9E3779B9)
                ^ np.uint32(seed)
                ^ np.uint32((octave * 0xA511E9B3) & 0xFFFFFFFF)
            )
            value = self._hash32(value)
            result += ((value & np.uint32(0xFFFF)).astype(np.float32) / 65535.0) * amplitude
            weight += amplitude
            amplitude *= 0.55
            scale *= 2
        return result / max(weight, 0.0001)

    def _luma_noise(self, width: int, height: int, octaves: int, seed: int):
        np = self._np
        yy, xx = np.mgrid[0:height, 0:width].astype(np.uint32)
        result = np.zeros((height, width), dtype=np.float32)
        weight, amplitude, scale = 0.0, 1.0, 64
        for octave in range(max(1, min(6, int(octaves)))):
            value = (
                (xx // np.uint32(scale)) * np.uint32(0x1F123BB5)
                ^ (yy // np.uint32(scale)) * np.uint32(0x9E3779B9)
                ^ np.uint32(seed)
                ^ np.uint32((octave * 0xA511E9B3) & 0xFFFFFFFF)
            )
            value = self._hash32(value)
            result += ((value & np.uint32(0xFFFF)).astype(np.float32) / 65535.0) * amplitude
            weight += amplitude
            amplitude *= 0.55
            scale = max(1, scale // 2)
        return result / max(weight, 0.0001)

    def _blend(self, node: TransitionNode, inputs: list[Any], progress: float):
        np = self._np
        if len(inputs) < 2:
            raise ValueError("Un nœud de fusion exige deux calques.")
        a = inputs[0].astype(np.float32) / 255.0
        b = inputs[1].astype(np.float32) / 255.0
        mask = inputs[2] if len(inputs) > 2 else self._animated(node, "opacity", progress, _smootherstep(progress))
        if not hasattr(mask, "shape"):
            mask = np.full(a.shape[:2], float(mask), dtype=np.float32)
        mask = np.clip(mask.astype(np.float32), 0.0, 1.0)[..., None]
        mode = str(node.parameters.get("mode", node.parameters.get("blend_mode", "normal")))
        native_blend = getattr(self._primitive_backend, "blend_frames", None)
        if node.kind == "blend" and mode == "normal" and callable(native_blend):
            native_a = np.clip(a * 255.0, 0, 255).astype(np.uint8)
            native_b = np.clip(b * 255.0, 0, 255).astype(np.uint8)
            native_mask = np.clip(mask[..., 0] * 255.0 + 0.5, 0, 255).astype(np.uint8)
            result = native_blend(
                native_a.tobytes(),
                native_b.tobytes(),
                native_mask.tobytes(),
                native_a.shape[1],
                native_a.shape[0],
            )
            return np.frombuffer(result, dtype=np.uint8).reshape(native_a.shape).copy()
        if mode == "multiply":
            effected = a * b
        elif mode == "screen":
            effected = 1.0 - (1.0 - a) * (1.0 - b)
        elif mode == "add":
            effected = np.clip(a + b, 0.0, 1.0)
        elif mode == "overlay":
            effected = np.where(a <= 0.5, 2.0 * a * b, 1.0 - 2.0 * (1.0 - a) * (1.0 - b))
        else:
            effected = b
        alpha = mask * b[..., 3:4]
        rgb = a[..., :3] * (1.0 - alpha) + effected[..., :3] * alpha
        out_alpha = a[..., 3:4] + alpha * (1.0 - a[..., 3:4])
        return np.concatenate((rgb, out_alpha), axis=2) * 255.0

    def _blur(self, frame, radius: float):
        radius_i = max(0, min(64, round(radius)))
        if radius_i <= 0:
            return frame
        native_blur = getattr(self._primitive_backend, "blur_frame", None)
        if callable(native_blur):
            source = self._np.clip(frame, 0, 255).astype(self._np.uint8)
            result = native_blur(
                source.tobytes(), source.shape[1], source.shape[0], radius_i
            )
            return self._np.frombuffer(result, dtype=self._np.uint8).reshape(source.shape).copy()
        if self._cv2 is not None:
            kernel = radius_i * 2 + 1
            return self._cv2.GaussianBlur(frame, (kernel, kernel), 0)
        # True radius-dependent separable box blur for the dependency-free CPU
        # fallback.  The former four-roll approximation stopped changing above
        # radius 4, which made stronger package settings visually ineffective.
        result = frame.astype(self._np.float32)
        for axis in (1, 0):
            moved = self._np.moveaxis(result, axis, 0)
            zero = self._np.zeros((1, *moved.shape[1:]), dtype=self._np.float32)
            cumulative = self._np.concatenate(
                (zero, self._np.cumsum(moved, axis=0, dtype=self._np.float32)), axis=0
            )
            coordinates = self._np.arange(moved.shape[0])
            starts = self._np.maximum(0, coordinates - radius_i)
            ends = self._np.minimum(moved.shape[0], coordinates + radius_i + 1)
            counts = (ends - starts).reshape((-1,) + (1,) * (moved.ndim - 1))
            moved = self._np.floor((cumulative[ends] - cumulative[starts]) / counts + 0.5)
            result = self._np.moveaxis(moved, 0, axis)
        return result

    def _transform(self, program: TransitionProgram, frame, node: TransitionNode, progress: float):
        angle = max(-1440.0, min(1440.0, self._animated(node, "rotation", progress, 0.0)))
        scale = max(0.02, min(20.0, self._animated(node, "scale", progress, 1.0)))
        x = self._animated(node, "x", progress, 0.0)
        y = self._animated(node, "y", progress, 0.0)
        vectors = {"left": (-1.0, 0.0), "right": (1.0, 0.0), "up": (0.0, -1.0), "down": (0.0, 1.0)}
        vx, vy = vectors.get(str(node.parameters.get("direction", "right")), (1.0, 0.0))
        distance = self._animated(node, "distance", progress, 0.0)
        motion_strength = max(0.0, min(3.0, self._animated(node, "motion_strength", progress, 1.0)))
        x += vx * distance * motion_strength
        y += vy * distance * motion_strength
        shake = max(0.0, min(0.25, self._animated(node, "shake", progress, 0.0)))
        if shake > 0.0:
            cycles = max(0.5, min(20.0, self._animated(node, "shake_cycles", progress, 5.0)))
            phase, envelope = 2.0 * pi * cycles * progress, sin(pi * progress)
            x += shake * envelope * (0.72 * sin(phase) + 0.28 * sin(phase * 2.13 + 0.7))
            y += shake * envelope * (0.65 * sin(phase * 1.37 + 1.2) + 0.35 * sin(phase * 2.71))
            angle += self._animated(node, "shake_rotation", progress, 0.0) * envelope * sin(phase * 1.61 + 0.35)
        x = max(-4.0, min(4.0, x)) * program.width
        y = max(-4.0, min(4.0, y)) * program.height
        border = str(node.parameters.get("border", "stretch"))
        if bool(node.parameters.get("auto_overscan", False)):
            radians = angle * pi / 180.0
            ac, asi = abs(cos(radians)), abs(sin(radians))
            cover_x = ac + program.height / max(1.0, program.width) * asi + 2.0 * abs(x) / max(1.0, program.width)
            cover_y = ac + program.width / max(1.0, program.height) * asi + 2.0 * abs(y) / max(1.0, program.height)
            scale = max(scale, cover_x, cover_y)
        if abs(angle) <= 1e-6 and abs(scale - 1.0) <= 1e-6 and abs(x) <= 0.01 and abs(y) <= 0.01:
            return frame
        return self._warp(program, frame, angle=angle, scale=scale, x=x, y=y, border=border)

    def _warp(self, program: TransitionProgram, frame, *, angle: float, scale: float, x: float, y: float, border: str = "stretch"):
        np = self._np
        height, width = program.height, program.width
        yy, xx = self._coordinate_grid(height, width)
        cx, cy = (width - 1) / 2.0 + x, (height - 1) / 2.0 + y
        radians = -angle * pi / 180.0
        cosine, sine = cos(radians) / scale, sin(radians) / scale
        dx, dy = xx - cx, yy - cy
        source_x = cosine * dx - sine * dy + (width - 1) / 2.0
        source_y = sine * dx + cosine * dy + (height - 1) / 2.0
        return self._sample(frame, source_x, source_y, border=border)

    def _motion_blur(self, program: TransitionProgram, frame, node: TransitionNode, progress: float):
        np = self._np
        amount = max(0.0, self._animated(node, "amount", progress, 0.0))
        if amount <= 0.0001:
            return frame
        samples = max(3, min(23, int(node.parameters.get("samples", 11))))
        if samples % 2 == 0:
            samples += 1
        border = str(node.parameters.get("border", "mirror"))
        effect = str(node.parameters.get("effect", "directional"))
        height, width = program.height, program.width
        if effect != "directional":
            pixels = int(width) * int(height)
            if pixels >= 3840 * 2160:
                samples = min(samples, 7)
            elif pixels >= 1920 * 1080:
                samples = min(samples, 9)
            elif pixels >= 1280 * 720:
                samples = min(samples, 11)
            if samples % 2 == 0:
                samples = max(3, samples - 1)
        yy, xx = self._coordinate_grid(height, width)
        result = np.zeros_like(frame, dtype=np.float32)
        if effect == "directional":
            angles = {"right": 0.0, "down": 90.0, "left": 180.0, "up": -90.0}
            default_angle = angles.get(str(node.parameters.get("direction", "right")), 0.0)
            angle_degrees = max(-1440.0, min(1440.0, self._animated(node, "angle", progress, default_angle)))
            # Match the ABI-8 fast path for the common horizontal/vertical
            # cases. OpenCV's boxFilter is vectorised and avoids allocating a
            # full remap grid for every temporal tap.
            canonical = ((angle_degrees % 360.0) + 360.0) % 360.0
            axis_horizontal = min(abs(canonical), abs(canonical - 180.0), abs(canonical - 360.0)) < 1e-4
            axis_vertical = min(abs(canonical - 90.0), abs(canonical - 270.0)) < 1e-4
            if self._cv2 is not None and (axis_horizontal or axis_vertical):
                downsample = 1
                pixels = int(width) * int(height)
                if amount >= 12.0:
                    if pixels >= 3840 * 2160: downsample = 6
                    elif pixels >= 1920 * 1080: downsample = 3
                    elif pixels >= 1280 * 720: downsample = 2
                source = frame
                if downsample >= 2:
                    small_w = (width + downsample - 1) // downsample
                    small_h = (height + downsample - 1) // downsample
                    xs = np.minimum(np.arange(small_w) * downsample + downsample // 2, width - 1)
                    ys = np.minimum(np.arange(small_h) * downsample + downsample // 2, height - 1)
                    source = frame[ys[:, None], xs[None, :]]
                    effective_amount = amount / downsample
                else:
                    effective_amount = amount
                radius_i = max(1, min(48, int(min(96.0, effective_amount) * 0.5 + 0.5)))
                kernel = (2 * radius_i + 1, 1) if axis_horizontal else (1, 2 * radius_i + 1)
                border_mode = self._cv2.BORDER_REFLECT_101 if border in {"mirror", "reflect"} else self._cv2.BORDER_REPLICATE
                blurred = self._cv2.blur(source, kernel, borderType=border_mode)
                if downsample >= 2:
                    return np.repeat(np.repeat(blurred, downsample, axis=0), downsample, axis=1)[:height, :width]
                return blurred
            angle = angle_degrees * pi / 180.0
            vx, vy = cos(angle) * min(96.0, amount), sin(angle) * min(96.0, amount)
            for index in range(samples):
                t = index / max(1, samples - 1) - 0.5
                result += self._sample(frame, xx + vx * t, yy + vy * t, border=border).astype(np.float32)
        else:
            amount = min(1.0, amount)
            pixels = int(width) * int(height)
            downsample = 1
            if amount >= 0.12:
                if pixels >= 3840 * 2160: downsample = 5 if amount < 0.35 else 8
                elif pixels >= 1920 * 1080: downsample = 3 if amount < 0.35 else 5
                elif pixels >= 1280 * 720: downsample = 2 if amount < 0.35 else 3
                elif pixels >= 960 * 540 and amount >= 0.35: downsample = 2
            if downsample >= 2:
                # Same centre-sample/downsample and nearest reconstruction as
                # the native ABI-8 routine so fallback and native stay close.
                small_w = (width + downsample - 1) // downsample
                small_h = (height + downsample - 1) // downsample
                xs = np.minimum(np.arange(small_w) * downsample + downsample // 2, width - 1)
                ys = np.minimum(np.arange(small_h) * downsample + downsample // 2, height - 1)
                low = frame[ys[:, None], xs[None, :]]
                samples = min(samples, 7)
                if samples % 2 == 0: samples = max(3, samples - 1)
                low_program = type("_P", (), {"width": small_w, "height": small_h})()
                lyy, lxx = self._coordinate_grid(small_h, small_w)
                center_x = self._animated(node, "center_x", progress, 0.5) * small_w
                center_y = self._animated(node, "center_y", progress, 0.5) * small_h
                vx, vy = lxx - center_x, lyy - center_y
                low_result = np.zeros_like(low, dtype=np.float32)
                for index in range(samples):
                    t = index / max(1, samples - 1) - 0.5
                    if effect in {"spin", "rotation"}:
                        sample_angle = t * amount * 0.42
                        c, ss = cos(sample_angle), sin(sample_angle)
                        source_x = center_x + vx * c - vy * ss
                        source_y = center_y + vx * ss + vy * c
                    else:
                        factor = 1.0 + t * amount * 0.42
                        source_x = center_x + vx * factor
                        source_y = center_y + vy * factor
                    low_result += self._sample(low, source_x, source_y, border=border).astype(np.float32)
                low_result = np.clip(low_result / samples, 0, 255).astype(frame.dtype)
                return np.repeat(np.repeat(low_result, downsample, axis=0), downsample, axis=1)[:height, :width]
            center_x = self._animated(node, "center_x", progress, 0.5) * width
            center_y = self._animated(node, "center_y", progress, 0.5) * height
            vx, vy = xx - center_x, yy - center_y
            for index in range(samples):
                t = index / max(1, samples - 1) - 0.5
                if effect in {"spin", "rotation"}:
                    sample_angle = t * amount * 0.42
                    c, ss = cos(sample_angle), sin(sample_angle)
                    source_x = center_x + vx * c - vy * ss
                    source_y = center_y + vx * ss + vy * c
                else:
                    factor = 1.0 + t * amount * 0.42
                    source_x = center_x + vx * factor
                    source_y = center_y + vy * factor
                result += self._sample(frame, source_x, source_y, border=border).astype(np.float32)
        return np.clip(result / samples, 0, 255)

    def _deform(self, program: TransitionProgram, frame, node: TransitionNode, progress: float):
        np = self._np
        height, width = program.height, program.width
        yy, xx = self._coordinate_grid(height, width)
        cx = self._animated(node, "center_x", progress, 0.5) * width
        cy = self._animated(node, "center_y", progress, 0.5) * height
        dx = (xx - cx) / max(1.0, width)
        dy = (yy - cy) / max(1.0, height)
        radius = np.sqrt(dx * dx + dy * dy)
        effect = str(node.parameters.get("effect", "ripple"))
        strength = self._animated(node, "strength", progress, 1.0)
        zoom = max(0.05, self._animated(node, "zoom", progress, 1.0))
        if effect == "spiral":
            turns = self._animated(node, "turns", progress, 1.0)
            theta = np.arctan2(dy, dx) + turns * 2.0 * pi * (1.0 - np.clip(radius * 1.7, 0.0, 1.0)) * strength
            source_x = cx + np.cos(theta) * radius * width / zoom
            source_y = cy + np.sin(theta) * radius * height / zoom
        elif effect == "wave":
            amount = strength * min(width, height) * 0.06
            source_x = xx + np.sin(yy / max(1.0, height) * pi * 8.0 + progress * pi * 2.0) * amount
            source_y = yy
        else:
            amount = np.sin(radius * 55.0 - progress * pi * 6.0) * strength * 0.018
            source_x = xx + dx * amount * width
            source_y = yy + dy * amount * height
        return self._sample(frame, source_x, source_y, border="mirror")

    def _sample(self, frame, source_x, source_y, *, border: str = "mirror"):
        if self._cv2 is not None:
            return self._cv2.remap(
                frame, source_x.astype(self._np.float32), source_y.astype(self._np.float32),
                interpolation=self._cv2.INTER_LINEAR,
                borderMode=(self._cv2.BORDER_REFLECT_101 if border in {"mirror", "reflect"} else self._cv2.BORDER_REPLICATE),
            )
        if border in {"mirror", "reflect"}:
            def reflected(values, maximum):
                if maximum <= 0:
                    return self._np.zeros_like(values)
                period = maximum * 2
                values = self._np.mod(values, period)
                return self._np.where(values > maximum, period - values, values)
            source_x = reflected(source_x, frame.shape[1] - 1)
            source_y = reflected(source_y, frame.shape[0] - 1)
        x = self._np.clip(self._np.rint(source_x), 0, frame.shape[1] - 1).astype(self._np.int32)
        y = self._np.clip(self._np.rint(source_y), 0, frame.shape[0] - 1).astype(self._np.int32)
        return frame[y, x]

    def _shader(self, frame, node: TransitionNode, progress: float):
        np = self._np
        effect = str(node.parameters.get("effect", "vignette_glow"))
        amount = max(0.0, self._animated(node, "amount", progress, 0.5))
        if amount <= 0.0001:
            return frame
        source = frame.astype(np.float32)
        if effect == "chromatic_split":
            offset = max(1, round(amount * frame.shape[1] * 0.025))
            result = source.copy()
            coordinates = np.arange(frame.shape[1])
            result[..., 0] = source[..., np.clip(coordinates - offset, 0, frame.shape[1] - 1), 0]
            result[..., 2] = source[..., np.clip(coordinates + offset, 0, frame.shape[1] - 1), 2]
            return result
        if effect == "bloom":
            blurred = self._blur(frame, max(1, amount * 18)).astype(np.float32)
            return np.clip(source + blurred * amount * 0.45, 0, 255)
        if effect == "grayscale":
            gray = source[..., :3].mean(axis=2, keepdims=True)
            source[..., :3] = source[..., :3] * (1.0 - amount) + gray * amount
            return source
        height, width = frame.shape[:2]
        yy, xx = self._coordinate_grid(height, width)
        distance = np.sqrt(((xx / width) - 0.5) ** 2 + ((yy / height) - 0.5) ** 2)
        glow = np.clip(1.0 - distance * 1.7, 0.0, 1.0)[..., None]
        source[..., :3] = np.clip(source[..., :3] + glow * amount * 85.0, 0, 255)
        return source

    def _color_grade(self, frame, node: TransitionNode, progress: float):
        np = self._np
        exposure = self._animated(node, "exposure", progress, 0.0)
        temperature = max(-1.0, min(1.0, self._animated(node, "temperature", progress, 0.0)))
        tint = max(-1.0, min(1.0, self._animated(node, "tint", progress, 0.0)))
        saturation = max(0.0, min(3.0, self._animated(node, "saturation", progress, 1.0)))
        contrast = max(0.0, min(3.0, self._animated(node, "contrast", progress, 1.0)))
        if (
            abs(exposure) <= 1e-6 and abs(temperature) <= 1e-6
            and abs(tint) <= 1e-6 and abs(saturation - 1.0) <= 1e-6
            and abs(contrast - 1.0) <= 1e-6
        ):
            return frame
        source = frame.astype(np.float32) / 255.0
        rgb = source[..., :3] * (2.0 ** max(-8.0, min(8.0, exposure)))
        rgb[..., 0] *= 1.0 + temperature * 0.20 - tint * 0.04
        rgb[..., 1] *= 1.0 + tint * 0.12
        rgb[..., 2] *= 1.0 - temperature * 0.20 - tint * 0.04
        luma = rgb[..., 0:1] * 0.2126 + rgb[..., 1:2] * 0.7152 + rgb[..., 2:3] * 0.0722
        rgb = luma + (rgb - luma) * saturation
        rgb = (rgb - 0.5) * contrast + 0.5
        source[..., :3] = np.clip(rgb, 0.0, 1.0)
        return source * 255.0

    def _light_gradient(self, program: TransitionProgram, node: TransitionNode, progress: float):
        np = self._np
        height, width = program.height, program.width
        yy, xx = self._coordinate_grid(height, width)
        style = str(node.parameters.get("style", "linear"))
        color = _parse_color(node.parameters.get("color", "#ffffff"))
        if style in {"leak", "flare", "burn"}:
            xn, yn = (xx + 0.5) / width, (yy + 0.5) / height
            intensity = max(0.0, min(4.0, self._animated(node, "intensity", progress, 1.0)))
            scale = max(0.25, min(3.0, self._animated(node, "scale", progress, 1.0)))
            softness = max(0.01, min(1.0, self._animated(node, "softness", progress, 0.18)))
            seed_phase = (program.random_seed & 1023) / 1023.0 * pi * 2.0
            if style == "leak":
                cx = -0.18 + progress * 1.36
                cy = 0.53 + 0.14 * np.sin(progress * pi * 2.0 + seed_phase)
                d1 = np.sqrt(((xn - cx) / (0.55 * scale)) ** 2 + ((yn - cy) / (0.32 * scale)) ** 2)
                d2 = np.sqrt(((xn - (cx - 0.18)) / (0.32 * scale)) ** 2 + ((yn - (cy + 0.18)) / (0.48 * scale)) ** 2)
                field = np.maximum(1.0 - d1, 0.62 * (1.0 - d2))
                texture = 0.78 + 0.12 * np.sin(xn * 19.0 + yn * 7.0 + seed_phase) + 0.10 * np.sin(yn * 31.0 - xn * 5.0 - seed_phase)
                alpha = np.clip(field / softness, 0.0, 1.0)
                alpha = alpha * alpha * alpha * (alpha * (alpha * 6.0 - 15.0) + 10.0)
                alpha *= np.clip(texture, 0.5, 1.0) * intensity
            elif style == "flare":
                cx = -0.22 + progress * 1.44
                cy = 0.5 + 0.025 * np.sin(seed_phase)
                halo = np.maximum(0.0, 1.0 - np.sqrt(((xn - cx) / (0.34 * scale)) ** 2 + ((yn - cy) / (0.34 * scale)) ** 2))
                line = 1.0 - np.clip(np.abs(yn - cy) / (0.018 + 0.055 * softness), 0.0, 1.0)
                core = 1.0 - np.clip(np.abs(xn - cx) / (0.055 + 0.08 * softness), 0.0, 1.0)
                line = line * line * line * (line * (line * 6.0 - 15.0) + 10.0)
                core = core * core * core * (core * (core * 6.0 - 15.0) + 10.0)
                alpha = np.maximum(halo * 0.72, line * 0.52 + core * 0.34) * intensity
            else:
                irregular = 0.055 * np.sin(yn * 17.0 + seed_phase) + 0.025 * np.sin(yn * 43.0 - seed_phase * 0.7)
                edge = -0.12 + progress * 1.24 + irregular
                distance = np.abs(xn - edge)
                ring = 1.0 - np.clip(distance / (0.025 + 0.09 * softness), 0.0, 1.0)
                haze = 1.0 - np.clip(distance / (0.12 + 0.18 * softness), 0.0, 1.0)
                ring = ring * ring * ring * (ring * (ring * 6.0 - 15.0) + 10.0)
                haze = haze * haze * haze * (haze * (haze * 6.0 - 15.0) + 10.0)
                alpha = (ring * 0.85 + haze * 0.28) * intensity
            result = np.empty((height, width, 4), dtype=np.float32)
            result[..., 0], result[..., 1], result[..., 2] = color[:3]
            result[..., 3] = np.clip(alpha * color[3], 0.0, 255.0)
            return result
        angle = max(-1440.0, min(1440.0, self._animated(node, "angle", progress, 0.0))) * pi / 180.0
        band_width = max(0.01, min(1.5, self._animated(node, "width", progress, 0.18)))
        softness = max(0.001, self._animated(node, "softness", progress, 0.12))
        intensity = max(0.0, min(4.0, self._animated(node, "intensity", progress, 1.0)))
        # Keep preview/reference and native export centred on the same sweep.
        position = -0.75 + progress * 1.5
        projection = ((xx + 0.5) / width - 0.5) * cos(angle) + ((yy + 0.5) / height - 0.5) * sin(angle)
        alpha = 1.0 - np.clip((np.abs(projection - position) - band_width * 0.5) / softness, 0.0, 1.0)
        alpha = alpha * alpha * alpha * (alpha * (alpha * 6.0 - 15.0) + 10.0)
        result = np.empty((height, width, 4), dtype=np.float32)
        result[..., 0], result[..., 1], result[..., 2] = color[:3]
        result[..., 3] = np.clip(alpha * intensity * color[3], 0.0, 255.0)
        return result

    def _sprite(
        self, program: TransitionProgram, base, node: TransitionNode,
        progress: float, assets: Mapping[str, Any],
    ):
        asset = assets.get(str(node.parameters.get("asset", "")))
        opacity = self._sprite_opacity(node, progress)
        if asset is None or opacity <= 0.0001:
            return base
        if isinstance(asset, RgbaAsset):
            # RgbaAsset is validated and fingerprinted once at construction.
            sprite = self._np.frombuffer(asset.rgba, dtype=self._np.uint8).reshape(
                (asset.height, asset.width, 4)
            )
        else:
            data = bytes(asset)
            if len(data) != program.width * program.height * 4:
                raise ValueError("Un sprite brut doit avoir la taille du canevas.")
            sprite = self._np.frombuffer(data, dtype=self._np.uint8).reshape(
                (program.height, program.width, 4)
            )

        scale = max(0.02, self._animated(node, "scale", progress, 1.0))
        scaled_w = max(1, round(sprite.shape[1] * scale))
        scaled_h = max(1, round(sprite.shape[0] * scale))
        if (scaled_w, scaled_h) != (sprite.shape[1], sprite.shape[0]):
            if self._cv2 is not None:
                sprite = self._cv2.resize(
                    sprite, (scaled_w, scaled_h), interpolation=self._cv2.INTER_LINEAR
                )
            else:
                ys = self._np.linspace(0, sprite.shape[0] - 1, scaled_h).astype(int)
                xs = self._np.linspace(0, sprite.shape[1] - 1, scaled_w).astype(int)
                sprite = sprite[ys][:, xs]

        if str(node.parameters.get("motion", "")) == "mouse_bite":
            p = max(0.0, min(1.0, float(progress)))
            rotation = -4.0 + 8.0 * sin(pi * p)
            sprite_ratio = scaled_w / max(1.0, float(program.width))
            center_x = 1.0 + 0.62 * sprite_ratio - (1.0 + 1.24 * sprite_ratio) * p
            center_y = (
                0.50 + 0.16 * sin(4.2 * pi * p)
                + 0.018 * sin(18.0 * pi * p) * sin(pi * p)
            )
        else:
            rotation = self._animated(node, "rotation", progress, 0.0)
            center_x = self._animated(node, "x", progress, 0.5)
            center_y = self._animated(node, "y", progress, 0.5)

        if abs(rotation) > 0.001:
            sprite = self._rotate_sprite(sprite, rotation)
        render_h, render_w = sprite.shape[:2]
        x = round(center_x * program.width - render_w / 2)
        y = round(center_y * program.height - render_h / 2)
        return self._overlay_patch(
            base, sprite, x, y, opacity,
            str(node.parameters.get("blend_mode", "normal")),
        )

    def _rotate_sprite(self, sprite, angle: float):
        height, width = sprite.shape[:2]
        radians = angle * pi / 180.0
        cosine, sine = abs(cos(radians)), abs(sin(radians))
        bound_w = max(1, int(self._np.ceil(width * cosine + height * sine)))
        bound_h = max(1, int(self._np.ceil(height * cosine + width * sine)))
        if self._cv2 is not None:
            center = ((width - 1) / 2.0, (height - 1) / 2.0)
            matrix = self._cv2.getRotationMatrix2D(center, angle, 1.0)
            matrix[0, 2] += (bound_w - 1) / 2.0 - center[0]
            matrix[1, 2] += (bound_h - 1) / 2.0 - center[1]
            return self._cv2.warpAffine(
                sprite, matrix, (bound_w, bound_h), flags=self._cv2.INTER_LINEAR,
                borderMode=self._cv2.BORDER_CONSTANT, borderValue=(0, 0, 0, 0),
            )

        yy, xx = self._np.mgrid[0:bound_h, 0:bound_w].astype(self._np.float32)
        src_cx, src_cy = (width - 1) / 2.0, (height - 1) / 2.0
        dst_cx, dst_cy = (bound_w - 1) / 2.0, (bound_h - 1) / 2.0
        inverse = -angle * pi / 180.0
        dx, dy = xx - dst_cx, yy - dst_cy
        source_x = cos(inverse) * dx - sin(inverse) * dy + src_cx
        source_y = sin(inverse) * dx + cos(inverse) * dy + src_cy
        valid = (
            (source_x >= 0) & (source_x < width)
            & (source_y >= 0) & (source_y < height)
        )
        x = self._np.clip(self._np.rint(source_x), 0, width - 1).astype(self._np.int32)
        y = self._np.clip(self._np.rint(source_y), 0, height - 1).astype(self._np.int32)
        output = sprite[y, x].copy()
        output[~valid] = 0
        return output

    def _overlay_patch(self, base, patch, x: int, y: int, opacity: float, mode: str):
        x0, y0 = max(0, x), max(0, y)
        x1 = min(base.shape[1], x + patch.shape[1])
        y1 = min(base.shape[0], y + patch.shape[0])
        if x1 <= x0 or y1 <= y0 or opacity <= 0.0001:
            return base

        # Copy the canvas in its native dtype and promote only the intersecting
        # sprite patch. The old path converted an entire 1080p frame to
        # float32 even for a 100x100 sticker.
        output = base.copy()
        source = patch[y0 - y:y1 - y, x0 - x:x1 - x].astype(
            self._np.float32, copy=False
        )
        destination = output[y0:y1, x0:x1].astype(self._np.float32, copy=True)
        alpha = (source[..., 3:4] / 255.0) * max(0.0, min(1.0, opacity))
        if mode == "screen":
            styled = 255.0 - (255.0 - destination[..., :3]) * (255.0 - source[..., :3]) / 255.0
        elif mode == "multiply":
            styled = destination[..., :3] * source[..., :3] / 255.0
        elif mode == "add":
            styled = self._np.minimum(255.0, destination[..., :3] + source[..., :3])
        elif mode == "overlay":
            d = destination[..., :3] / 255.0
            q = source[..., :3] / 255.0
            styled = self._np.where(
                d <= 0.5, 2.0 * d * q, 1.0 - 2.0 * (1.0 - d) * (1.0 - q)
            ) * 255.0
        else:
            styled = source[..., :3]
        destination[..., :3] = destination[..., :3] * (1.0 - alpha) + styled * alpha
        destination[..., 3:4] = (
            destination[..., 3:4]
            + alpha * 255.0 * (1.0 - destination[..., 3:4] / 255.0)
        )
        if output.dtype == self._np.uint8:
            output[y0:y1, x0:x1] = self._np.clip(destination, 0, 255).astype(self._np.uint8)
        else:
            output[y0:y1, x0:x1] = destination
        return output

    def _particles(self, program: TransitionProgram, base, node: TransitionNode, progress: float):
        np = self._np
        output = base.copy()
        count = max(0, min(500, int(node.parameters.get("count", 60))))
        size = max(1, round(float(node.parameters.get("size", 0.015)) * min(program.width, program.height)))
        gravity = float(node.parameters.get("gravity", 0.6))
        colors = [_parse_color(item) for item in node.parameters.get("colors", ["#ffffff"])]
        for index in range(count):
            random = _hash32(program.random_seed ^ (index * 0x9E3779B9))
            start_x = (random & 0xFFFF) / 65535.0
            delay = ((random >> 16) & 0xFF) / 255.0 * 0.45
            local = max(0.0, min(1.0, (progress - delay) / max(0.01, 1.0 - delay)))
            drift = (((random >> 24) & 0xFF) / 255.0 - 0.5) * 0.28
            x = round((start_x + drift * sin(local * pi)) * program.width)
            y = round((-0.08 + local * (0.65 + gravity * local)) * program.height)
            half = max(1, size + (index % 3) - 1)
            x0, x1 = max(0, x - half), min(program.width, x + half + 1)
            y0, y1 = max(0, y - half), min(program.height, y + half + 1)
            if x1 > x0 and y1 > y0:
                output[y0:y1, x0:x1] = colors[index % len(colors)]
        return output



def _hash32(value: int) -> int:
    value &= 0xFFFFFFFF
    value ^= value >> 16
    value = (value * 0x7FEB352D) & 0xFFFFFFFF
    value ^= value >> 15
    value = (value * 0x846CA68B) & 0xFFFFFFFF
    return (value ^ (value >> 16)) & 0xFFFFFFFF


def _parse_color(value: Any) -> tuple[int, int, int, int]:
    if isinstance(value, (list, tuple)):
        items = [max(0, min(255, int(item))) for item in value]
        return tuple((items + [255, 255, 255, 255])[:4])  # type: ignore[return-value]
    text = str(value).strip().lstrip("#")
    if len(text) == 6:
        text += "ff"
    if len(text) != 8:
        return 255, 255, 255, 255
    try:
        return tuple(int(text[index:index + 2], 16) for index in range(0, 8, 2))  # type: ignore[return-value]
    except ValueError:
        return 255, 255, 255, 255
