from __future__ import annotations

"""Off-screen RGBA compositors for Transition Runtime V2."""

from abc import ABC, abstractmethod
from dataclasses import dataclass
from contextlib import contextmanager
import ctypes
from math import pi, sin
import os
import threading
from pathlib import Path
from typing import Any, Mapping

from .program import TransitionProgram


class _NativeBuffer:
    __slots__ = ("array", "size")

    def __init__(self, array: Any, size: int) -> None:
        self.array = array
        self.size = int(size)

    def __len__(self) -> int:
        return self.size

    def __bytes__(self) -> bytes:
        return bytes(self.array)


@dataclass(frozen=True, slots=True)
class CompositorCapabilities:
    backend: str
    native: bool
    gpu: bool
    offscreen: bool
    deterministic: bool
    abi_version: int = 1
    gpu_scope: str = "none"
    detail: str = ""


class TransitionCompositor(ABC):
    @property
    @abstractmethod
    def capabilities(self) -> CompositorCapabilities:
        raise NotImplementedError

    @abstractmethod
    def render(
        self,
        program: TransitionProgram,
        frame_a: bytes,
        frame_b: bytes,
        progress: float,
        *,
        assets: dict[str, Any] | None = None,
    ) -> bytes:
        raise NotImplementedError


def _validate_frames(program: TransitionProgram, a: bytes, b: bytes) -> None:
    program.validate()
    expected = program.width * program.height * 4
    if len(a) != expected or len(b) != expected:
        raise ValueError(
            f"Image RGBA invalide : {len(a)}/{len(b)} octets, {expected} attendus."
        )


def _smootherstep(value: float) -> float:
    p = max(0.0, min(1.0, float(value)))
    return p * p * p * (p * (p * 6.0 - 15.0) + 10.0)


def _parse_rgba_color(value: Any) -> tuple[int, int, int, int]:
    text = str(value).strip().lstrip("#")
    if len(text) == 6:
        text += "ff"
    if len(text) != 8:
        return (255, 255, 255, 255)
    try:
        return tuple(int(text[index:index + 2], 16) for index in range(0, 8, 2))  # type: ignore[return-value]
    except ValueError:
        return (255, 255, 255, 255)


class NativeLibraryCompositor(TransitionCompositor):
    """ctypes bridge to Cuvio's additive ABI 3-8 creative compositor.

    The native DLL owns all pixel-heavy creative graph primitives. On Windows
    we additionally open the proven ABI 2 D3D11 helper beside it and use that
    helper for normal blends. If D3D11 cannot be created or is lost, the C++
    implementation remains available without falling back to Python.
    """

    _BLEND_MODES = {"normal": 0, "multiply": 1, "screen": 2, "add": 3, "overlay": 4}
    _DIRECTIONS = {"right": 0, "left": 1, "up": 2, "down": 3}
    _DEFORM = {"spiral": 0, "wave": 1, "ripple": 2}
    _SHADERS = {"chromatic_split": 0, "grayscale": 1, "vignette_glow": 2}
    _BORDERS = {"stretch": 0, "clamp": 0, "mirror": 1, "reflect": 1}
    _RADIAL_BLURS = {"zoom": 0, "spin": 1, "rotation": 1}
    _TILE_ORDERS = {"sequential": 0, "checker": 1, "random": 2}
    _LIGHT_STYLES = {"leak": 0, "flare": 1, "burn": 2}

    def __init__(self, library_path: str | Path) -> None:
        self.library_path = Path(library_path).resolve()
        self._library = ctypes.CDLL(str(self.library_path))
        self._library.cutdeck_transition_abi.restype = ctypes.c_uint32
        abi = int(self._library.cutdeck_transition_abi())
        if abi not in {1, 2, 3, 4, 5, 6, 7, 8}:
            raise RuntimeError(f"ABI du compositeur natif incompatible : {abi}")
        self._abi = abi
        pointer = ctypes.POINTER(ctypes.c_uint8)
        self._pointer = pointer
        self._library.cutdeck_blend_rgba.argtypes = (
            pointer, pointer, pointer, pointer, ctypes.c_uint64,
        )
        self._library.cutdeck_box_blur_rgba.argtypes = (
            pointer, pointer, ctypes.c_uint32, ctypes.c_uint32, ctypes.c_uint32,
        )
        self._library.cutdeck_box_blur_rgba.restype = ctypes.c_int
        self._library.cutdeck_mouse_bite_mask.argtypes = (
            pointer, ctypes.c_uint32, ctypes.c_uint32, ctypes.c_float, ctypes.c_uint32,
        )
        self._library.cutdeck_mouse_bite_mask.restype = ctypes.c_int
        self._gpu_library = None
        self._gpu_context: int | None = None
        self._gpu_hardware = False
        self._gpu_failed = False
        self._gpu_retry_used = False
        # D3D11/WARP contexts are not thread-safe. Preview, export and thumbnail
        # generation can legitimately share one compositor instance, so every
        # helper-context operation is serialised. CPU creative primitives remain
        # parallel because only the small GPU blend helper uses this lock.
        self._gpu_lock = threading.RLock()
        # Release/QA switch: Windows validation can force the deterministic C++
        # CPU path without renaming DLLs. Auto remains the production default.
        self._gpu_disabled = os.environ.get("CUVIO_TRANSITION_GPU", "auto").strip().lower() in {
            "0", "off", "false", "cpu", "disabled"
        }
        # Intermediate graph nodes keep their ctypes output buffers alive and
        # avoid converting every full-frame result to Python bytes. The mode is
        # thread-local because preview and export can render concurrently.
        self._graph_buffer_state = threading.local()
        if abi >= 3:
            self._bind_abi3()
            if abi >= 4:
                self._bind_abi4()
            if abi >= 5:
                self._bind_abi5()
            if abi >= 6:
                self._bind_abi6()
            if abi >= 7:
                self._bind_abi7()
            if abi >= 8:
                self._bind_abi8()
            # V0.4.5.22 keeps the proven D3D11 blend path from ABI 2 as a
            # companion DLL while the creative primitives live in ABI 3/4.
            helper = self.library_path.with_name("cutdeck_transition_compositor_v2.dll")
            if os.name == "nt" and helper.is_file() and not self._gpu_disabled:
                try:
                    gpu = ctypes.CDLL(str(helper))
                    gpu.cutdeck_transition_abi.restype = ctypes.c_uint32
                    if int(gpu.cutdeck_transition_abi()) >= 2:
                        gpu.cutdeck_gpu_create.argtypes = ()
                        gpu.cutdeck_gpu_create.restype = ctypes.c_void_p
                        gpu.cutdeck_gpu_destroy.argtypes = (ctypes.c_void_p,)
                        gpu.cutdeck_gpu_destroy.restype = None
                        gpu.cutdeck_gpu_is_hardware.argtypes = (ctypes.c_void_p,)
                        gpu.cutdeck_gpu_is_hardware.restype = ctypes.c_int
                        gpu.cutdeck_gpu_blend_rgba.argtypes = (
                            ctypes.c_void_p, pointer, pointer, pointer, pointer,
                            ctypes.c_uint32, ctypes.c_uint32,
                        )
                        gpu.cutdeck_gpu_blend_rgba.restype = ctypes.c_int
                        context = gpu.cutdeck_gpu_create()
                        if context:
                            self._gpu_library = gpu
                            self._gpu_context = int(context)
                            self._gpu_hardware = bool(gpu.cutdeck_gpu_is_hardware(context))
                except (OSError, AttributeError):
                    self._gpu_library = None
                    self._gpu_context = None
        elif abi >= 2 and not self._gpu_disabled:
            self._library.cutdeck_gpu_create.argtypes = ()
            self._library.cutdeck_gpu_create.restype = ctypes.c_void_p
            self._library.cutdeck_gpu_destroy.argtypes = (ctypes.c_void_p,)
            self._library.cutdeck_gpu_destroy.restype = None
            self._library.cutdeck_gpu_is_hardware.argtypes = (ctypes.c_void_p,)
            self._library.cutdeck_gpu_is_hardware.restype = ctypes.c_int
            self._library.cutdeck_gpu_blend_rgba.argtypes = (
                ctypes.c_void_p, pointer, pointer, pointer, pointer,
                ctypes.c_uint32, ctypes.c_uint32,
            )
            self._library.cutdeck_gpu_blend_rgba.restype = ctypes.c_int
            context = self._library.cutdeck_gpu_create()
            if context:
                self._gpu_library = self._library
                self._gpu_context = int(context)
                self._gpu_hardware = bool(self._library.cutdeck_gpu_is_hardware(context))

    def _bind_abi3(self) -> None:
        p = self._pointer
        u32, f32 = ctypes.c_uint32, ctypes.c_float
        signatures = {
            "cutdeck_blend_mode_rgba": ((p,p,p,p,u32,u32,u32), ctypes.c_int),
            "cutdeck_solid_rgba": ((p,u32,u32,ctypes.c_uint8,ctypes.c_uint8,ctypes.c_uint8,ctypes.c_uint8), ctypes.c_int),
            "cutdeck_mask_linear": ((p,u32,u32,f32,f32,u32), ctypes.c_int),
            "cutdeck_mask_circle": ((p,u32,u32,f32,f32,f32,f32), ctypes.c_int),
            "cutdeck_mask_noise": ((p,u32,u32,f32,f32,u32,u32), ctypes.c_int),
            "cutdeck_mask_iris": ((p,u32,u32,f32,f32,f32,f32), ctypes.c_int),
            "cutdeck_mask_bands": ((p,u32,u32,f32,f32,u32,u32,f32), ctypes.c_int),
            "cutdeck_mask_bites": ((p,u32,u32,f32,f32,u32,u32,f32,u32), ctypes.c_int),
            "cutdeck_transform_rgba": ((p,p,u32,u32,f32,f32,f32,f32), ctypes.c_int),
            "cutdeck_deform_rgba": ((p,p,u32,u32,u32,f32,f32,f32,f32,f32,f32), ctypes.c_int),
            "cutdeck_box_blur_rgba_ex": ((p,p,p,u32,u32,u32), ctypes.c_int),
            "cutdeck_shader_rgba": ((p,p,u32,u32,u32,f32), ctypes.c_int),
            "cutdeck_bloom_combine_rgba": ((p,p,p,u32,u32,f32), ctypes.c_int),
            "cutdeck_sprite_rgba": ((p,p,p,u32,u32,u32,u32,f32,f32,f32,f32,f32,u32), ctypes.c_int),
            "cutdeck_particles_rgba": ((p,p,u32,u32,f32,u32,u32,f32,u32,p,u32), ctypes.c_int),
        }
        for name, (args, result) in signatures.items():
            fn = getattr(self._library, name)
            fn.argtypes = args
            fn.restype = result

    def _bind_abi4(self) -> None:
        p = self._pointer
        u32, f32, u8 = ctypes.c_uint32, ctypes.c_float, ctypes.c_uint8
        signatures = {
            "cutdeck_mask_sectors": ((p,u32,u32,f32,f32,f32,u32,f32,f32,f32), ctypes.c_int),
            "cutdeck_mask_tiles": ((p,u32,u32,f32,u32,u32,f32,f32,u32,u32), ctypes.c_int),
            "cutdeck_mask_luma_noise": ((p,u32,u32,f32,f32,u32,u32,f32,u32), ctypes.c_int),
            "cutdeck_transform_rgba_ex": ((p,p,u32,u32,f32,f32,f32,f32,u32,u32), ctypes.c_int),
            "cutdeck_directional_blur_rgba": ((p,p,u32,u32,f32,f32,u32,u32), ctypes.c_int),
            "cutdeck_radial_blur_rgba": ((p,p,u32,u32,u32,f32,f32,f32,u32,u32), ctypes.c_int),
            "cutdeck_color_grade_rgba": ((p,p,u32,u32,f32,f32,f32,f32,f32), ctypes.c_int),
            "cutdeck_light_gradient_rgba": ((p,u32,u32,f32,f32,f32,f32,f32,u8,u8,u8,u8), ctypes.c_int),
        }
        for name, (args, result) in signatures.items():
            fn = getattr(self._library, name)
            fn.argtypes = args
            fn.restype = result

    def _bind_abi5(self) -> None:
        p = self._pointer
        u32, f32 = ctypes.c_uint32, ctypes.c_float
        signatures = {
            "cutdeck_mask_split_half": ((p,u32,u32,f32,f32,u32), ctypes.c_int),
            "cutdeck_mask_radial_wipe": ((p,u32,u32,f32,f32,f32,f32,f32,u32), ctypes.c_int),
            "cutdeck_mask_panel_flip": ((p,u32,u32,f32,u32,f32,f32,u32), ctypes.c_int),
            "cutdeck_mask_diagonal": ((p,u32,u32,f32,u32,f32,f32,u32), ctypes.c_int),
        }
        for name, (args, result) in signatures.items():
            fn = getattr(self._library, name)
            fn.argtypes = args
            fn.restype = result

    def _bind_abi6(self) -> None:
        p = self._pointer
        u32, f32, u8 = ctypes.c_uint32, ctypes.c_float, ctypes.c_uint8
        signatures = {
            "cutdeck_light_texture_rgba": ((p,u32,u32,f32,u32,f32,f32,f32,u32,u8,u8,u8,u8), ctypes.c_int),
            "cutdeck_mask_film_luma": ((p,u32,u32,f32,f32,f32,f32,u32,u32), ctypes.c_int),
        }
        for name, (args, result) in signatures.items():
            fn = getattr(self._library, name)
            fn.argtypes = args
            fn.restype = result

    def _bind_abi7(self) -> None:
        p = self._pointer
        self._library.cutdeck_alpha_over_rgba.argtypes = (
            p, p, p, ctypes.c_uint32, ctypes.c_uint32,
        )
        self._library.cutdeck_alpha_over_rgba.restype = ctypes.c_int

    def _bind_abi8(self) -> None:
        p = self._pointer
        self._library.cutdeck_radial_blur_rgba_fast.argtypes = (
            p, p, p, ctypes.c_uint32, ctypes.c_uint32, ctypes.c_uint32,
            ctypes.c_float, ctypes.c_float, ctypes.c_float, ctypes.c_uint32,
            ctypes.c_uint32, ctypes.c_uint32,
        )
        self._library.cutdeck_radial_blur_rgba_fast.restype = ctypes.c_int
        self._library.cutdeck_box_blur_rgba_fast.argtypes = (
            p, p, p, ctypes.c_uint32, ctypes.c_uint32, ctypes.c_uint32, ctypes.c_uint32,
        )
        self._library.cutdeck_box_blur_rgba_fast.restype = ctypes.c_int
        self._library.cutdeck_directional_blur_rgba_fast.argtypes = (
            p, p, p, ctypes.c_uint32, ctypes.c_uint32, ctypes.c_float, ctypes.c_float,
            ctypes.c_uint32, ctypes.c_uint32,
        )
        self._library.cutdeck_directional_blur_rgba_fast.restype = ctypes.c_int

    @property
    def supports_creative_graph(self) -> bool:
        return self._abi >= 3

    def close(self) -> None:
        with self._gpu_lock:
            context, self._gpu_context = self._gpu_context, None
            library = self._gpu_library
            self._gpu_library = None
            self._gpu_hardware = False
            if context and library is not None:
                library.cutdeck_gpu_destroy(ctypes.c_void_p(context))

    def __del__(self) -> None:
        try:
            self.close()
        except (AttributeError, OSError):
            pass

    @property
    def capabilities(self) -> CompositorCapabilities:
        return CompositorCapabilities(
            backend=(
                f"cutdeck_cpp_d3d11_abi{self._abi}"
                if self._gpu_context and self._gpu_hardware
                else f"cutdeck_cpp_warp_abi{self._abi}"
                if self._gpu_context
                else f"cutdeck_cpp_cpu_abi{self._abi}"
            ),
            native=True,
            gpu=bool(self._gpu_context),
            offscreen=True,
            deterministic=True,
            abi_version=self._abi,
            gpu_scope=(
                "blend_d3d11_graph_cpp" if self._gpu_context and self._gpu_hardware
                else "blend_warp_graph_cpp" if self._gpu_context
                else "graph_cpp" if self._abi >= 3 else "none"
            ),
            detail=(
                f"{self.library_path} • graphe C++ ABI {self._abi} • fusion D3D11 matérielle"
                if self._gpu_context and self._gpu_hardware
                else f"{self.library_path} • graphe C++ ABI {self._abi} • fusion D3D11 WARP"
                if self._gpu_context
                else f"{self.library_path} • graphe C++ ABI {self._abi}"
            ),
        )

    @contextmanager
    def graph_buffer_mode(self):
        previous = bool(getattr(self._graph_buffer_state, "enabled", False))
        self._graph_buffer_state.enabled = True
        # Each graph render gets fresh cursor positions but reuses the backing
        # buffers retained by this thread from the previous frame.  Kernels
        # fully overwrite their outputs, so zero-initialising 8 MiB buffers for
        # every node is pure overhead on 1080p playback.
        self._graph_buffer_state.cursors = {}
        if not hasattr(self._graph_buffer_state, "pools"):
            self._graph_buffer_state.pools = {}
        try:
            yield self
        finally:
            self._graph_buffer_state.enabled = previous

    def _finalize(self, output: Any) -> Any:
        if bool(getattr(self._graph_buffer_state, "enabled", False)):
            return _NativeBuffer(output, ctypes.sizeof(output))
        return bytes(output)

    @staticmethod
    def _buffer(data: Any) -> Any:
        # ``from_buffer_copy`` duplicated every full RGBA node before entering
        # C++.  A 480x270 portal graph consequently copied several megabytes per
        # displayed frame before doing any creative work.  ``c_char_p`` keeps
        # the immutable Python bytes object alive and exposes its existing
        # storage to the read-only native ABI without a staging allocation.
        if isinstance(data, _NativeBuffer):
            return ctypes.cast(data.array, ctypes.POINTER(ctypes.c_uint8))
        if not isinstance(data, bytes):
            data = bytes(data)
        return ctypes.cast(
            ctypes.c_char_p(data),
            ctypes.POINTER(ctypes.c_uint8),
        )

    def _output(self, size: int) -> Any:
        size = int(size)
        if bool(getattr(self._graph_buffer_state, "enabled", False)):
            pools = getattr(self._graph_buffer_state, "pools", {})
            cursors = getattr(self._graph_buffer_state, "cursors", {})
            pool = pools.setdefault(size, [])
            index = int(cursors.get(size, 0))
            # Under concurrent/stress graph evaluation a cursor can advance by
            # more than one slot before a size pool has grown. Grow to the exact
            # requested index instead of assuming a single missing slot.
            while len(pool) <= index:
                pool.append((ctypes.c_uint8 * size)())
            cursors[size] = index + 1
            self._graph_buffer_state.pools = pools
            self._graph_buffer_state.cursors = cursors
            # Keep at most the four most recently introduced buffer sizes per
            # thread (RGBA + mask for two preview resolutions in practice).
            while len(pools) > 4:
                stale = next(iter(pools))
                if stale == size and len(pools) > 1:
                    stale = next(key for key in pools if key != size)
                pools.pop(stale, None)
            return pool[index]
        return (ctypes.c_uint8 * size)()

    def _blend(self, a: bytes, b: bytes, mask: bytes, width: int, height: int) -> bytes:
        count = len(mask)
        a_buffer, b_buffer, mask_buffer = self._buffer(a), self._buffer(b), self._buffer(mask)
        output = self._output(count * 4)
        with self._gpu_lock:
            if self._gpu_context and not self._gpu_failed and self._gpu_library is not None:
                ok = self._gpu_library.cutdeck_gpu_blend_rgba(
                    ctypes.c_void_p(self._gpu_context), a_buffer, b_buffer, mask_buffer,
                    output, width, height,
                )
                if ok:
                    return self._finalize(output)
                library = self._gpu_library
                old_context = self._gpu_context
                self._gpu_context = None
                try:
                    library.cutdeck_gpu_destroy(ctypes.c_void_p(old_context))
                except (OSError, AttributeError):
                    pass
                if not self._gpu_retry_used:
                    self._gpu_retry_used = True
                    try:
                        context = library.cutdeck_gpu_create()
                    except (OSError, AttributeError):
                        context = None
                    if context:
                        self._gpu_context = int(context)
                        self._gpu_hardware = bool(library.cutdeck_gpu_is_hardware(context))
                        ok = library.cutdeck_gpu_blend_rgba(
                            ctypes.c_void_p(self._gpu_context), a_buffer, b_buffer, mask_buffer,
                            output, width, height,
                        )
                        if ok:
                            return self._finalize(output)
                self._gpu_failed = True
                # Destroy the failed helper context while still holding the same
                # recursive lock; the CPU path below remains available.
                self.close()
        self._library.cutdeck_blend_rgba(a_buffer, b_buffer, mask_buffer, output, count)
        return self._finalize(output)

    def blend_frames(self, a: bytes, b: bytes, mask: bytes, width: int, height: int, mode: str = "normal") -> bytes:
        expected = int(width) * int(height)
        if len(a) != expected*4 or len(b) != expected*4 or len(mask) != expected:
            raise ValueError("Buffers incompatibles avec le mélange natif.")
        if mode == "normal":
            return self._blend(a,b,mask,int(width),int(height))
        if self._abi < 3:
            raise RuntimeError("Les modes de fusion créatifs exigent l'ABI 3.")
        out=self._output(expected*4)
        ok=self._library.cutdeck_blend_mode_rgba(self._buffer(a),self._buffer(b),self._buffer(mask),out,width,height,self._BLEND_MODES.get(mode,0))
        if not ok: raise RuntimeError("Fusion C++ impossible.")
        return self._finalize(out)

    def alpha_over(self, base: bytes, overlay: bytes, width: int, height: int) -> bytes:
        expected = int(width) * int(height) * 4
        if len(base) != expected or len(overlay) != expected:
            raise ValueError("Buffers incompatibles avec la composition alpha native.")
        if self._abi < 7:
            raise RuntimeError("La composition de calques native exige l’ABI 7.")
        out = self._output(expected)
        ok = self._library.cutdeck_alpha_over_rgba(
            self._buffer(base), self._buffer(overlay), out, int(width), int(height)
        )
        if not ok:
            raise RuntimeError("Composition alpha C++ impossible.")
        return self._finalize(out)

    def blur_frame(self, frame: bytes, width: int, height: int, radius: int) -> bytes:
        radius=max(0,min(64,int(radius)))
        if radius <= 0:
            return frame
        out=self._output(len(frame)); src=self._buffer(frame)
        if self._abi >= 3:
            scratch=self._output(len(frame))
            pixels=int(width)*int(height); downsample=1
            # Strong lens/bloom blur is intentionally low-frequency.  Render it
            # at a reduced working resolution on HD/4K and reconstruct once.
            # This keeps 1080p creative transitions responsive without changing
            # geometry or transition timing.
            if self._abi >= 8 and radius >= 8:
                if pixels >= 3840*2160: downsample=8
                elif pixels >= 1920*1080: downsample=4
                elif pixels >= 1280*720: downsample=3
                elif pixels >= 960*540: downsample=2
            if self._abi >= 8 and downsample >= 2:
                ok=self._library.cutdeck_box_blur_rgba_fast(src,scratch,out,width,height,radius,downsample)
            else:
                ok=self._library.cutdeck_box_blur_rgba_ex(src,scratch,out,width,height,radius)
        else:
            ok=self._library.cutdeck_box_blur_rgba(src,out,width,height,radius)
        if not ok: raise RuntimeError("Le compositeur C++ n’a pas pu flouter l’image.")
        return self._finalize(out)

    def mask(self, program: TransitionProgram, node: Any, progress: float) -> bytes:
        if self._abi < 3: raise RuntimeError("Masques créatifs indisponibles avant ABI 3.")
        w,h=program.width,program.height
        out=self._output(w*h)
        gen=str(node.parameters.get("generator","linear"))
        if "softness_percent" in node.parameters:
            softness=max(0.0,min(100.0,float(node.parameters.get("softness_percent",10.0))))
            feather=max(0.001,0.01+softness/100.0*0.16)
        else:
            feather=max(0.001,float(node.parameters.get("feather",0.04)))
        if gen in {"sectors", "tiles", "luma_noise"} and self._abi < 4:
            raise RuntimeError("Ce masque exige le moteur natif ABI 4.")
        if gen in {"split_half", "radial_wipe", "panel_flip", "diagonal"} and self._abi < 5:
            raise RuntimeError("Ce masque exige le moteur natif ABI 5.")
        if gen == "film_luma" and self._abi < 6:
            raise RuntimeError("Ce masque exige le moteur natif ABI 6.")
        if gen == "mouse_bites":
            ok=self._library.cutdeck_mouse_bite_mask(out,w,h,ctypes.c_float(progress),program.random_seed)
        elif gen in {"circle","iris"}:
            if "center_x_percent" in node.parameters:
                cx=max(0.0,min(1.0,float(node.parameters.get("center_x_percent",50.0))/100.0))
                cy=max(0.0,min(1.0,float(node.parameters.get("center_y_percent",50.0))/100.0))
            else:
                cx=self._animated(node,"center_x",progress,0.5)
                cy=self._animated(node,"center_y",progress,0.5)
            if gen == "iris":
                ok=self._library.cutdeck_mask_iris(out,w,h,ctypes.c_float(progress),ctypes.c_float(cx),ctypes.c_float(cy),ctypes.c_float(feather))
            else:
                radius=self._animated(node,"radius",progress,progress*0.82)
                ok=self._library.cutdeck_mask_circle(out,w,h,ctypes.c_float(cx),ctypes.c_float(cy),ctypes.c_float(radius),ctypes.c_float(feather))
        elif gen == "bands":
            direction=self._DIRECTIONS.get(str(node.parameters.get("direction","right")),0)
            complexity=max(3,min(32,int(node.parameters.get("complexity",8))))
            stagger=max(0.0,min(0.95,float(node.parameters.get("stagger_percent",45.0))/100.0))
            ok=self._library.cutdeck_mask_bands(out,w,h,ctypes.c_float(progress),ctypes.c_float(feather),direction,complexity,ctypes.c_float(stagger))
        elif gen == "bites":
            direction=self._DIRECTIONS.get(str(node.parameters.get("direction","right")),0)
            complexity=max(4,min(18,int(node.parameters.get("complexity",8))))
            intensity=max(0.1,min(1.0,float(node.parameters.get("intensity_percent",72.0))/100.0))
            # Match the historical Studio matte softness instead of the wider
            # generic graph feather.  The C++ kernel receives normalized
            # softness and converts it to pixel space.
            softness=max(0.0,min(100.0,float(node.parameters.get("softness_percent",12.0))))
            bite_feather=max(0.001,0.002+0.045*softness/100.0)
            ok=self._library.cutdeck_mask_bites(out,w,h,ctypes.c_float(progress),ctypes.c_float(bite_feather),direction,complexity,ctypes.c_float(intensity),program.random_seed)
        elif gen == "sectors":
            sectors=max(2,min(64,int(node.parameters.get("sectors",12))))
            stagger=max(0.0,min(0.9,float(node.parameters.get("stagger",0.35))))
            rotation=max(-1440.0,min(1440.0,self._animated(node,"rotation",progress,0.0)))
            cx=self._animated(node,"center_x",progress,0.5); cy=self._animated(node,"center_y",progress,0.5)
            ok=self._library.cutdeck_mask_sectors(out,w,h,ctypes.c_float(progress),ctypes.c_float(cx),ctypes.c_float(cy),sectors,ctypes.c_float(stagger),ctypes.c_float(feather),ctypes.c_float(rotation))
        elif gen == "tiles":
            columns=max(1,min(32,int(node.parameters.get("columns",6)))); rows=max(1,min(32,int(node.parameters.get("rows",4))))
            stagger=max(0.0,min(0.9,float(node.parameters.get("stagger",0.35))))
            order=self._TILE_ORDERS.get(str(node.parameters.get("order","sequential")),0)
            ok=self._library.cutdeck_mask_tiles(out,w,h,ctypes.c_float(progress),columns,rows,ctypes.c_float(stagger),ctypes.c_float(feather),order,program.random_seed)
        elif gen == "luma_noise":
            octaves=max(1,min(6,int(node.parameters.get("octaves",4)))); contrast=max(0.1,min(4.0,float(node.parameters.get("contrast",1.4)))); invert=1 if bool(node.parameters.get("invert",False)) else 0
            ok=self._library.cutdeck_mask_luma_noise(out,w,h,ctypes.c_float(progress),ctypes.c_float(feather),octaves,program.random_seed,ctypes.c_float(contrast),invert)
        elif gen == "split_half":
            side=0 if str(node.parameters.get("side","left"))=="left" else 1
            ok=self._library.cutdeck_mask_split_half(out,w,h,ctypes.c_float(progress),ctypes.c_float(feather),side)
        elif gen == "radial_wipe":
            cx=self._animated(node,"center_x",progress,0.5);cy=self._animated(node,"center_y",progress,0.5);rotation=self._animated(node,"rotation",progress,-90.0);clockwise=1 if bool(node.parameters.get("clockwise",True)) else 0
            ok=self._library.cutdeck_mask_radial_wipe(out,w,h,ctypes.c_float(progress),ctypes.c_float(cx),ctypes.c_float(cy),ctypes.c_float(rotation),ctypes.c_float(feather),clockwise)
        elif gen == "panel_flip":
            panels=max(2,min(24,int(node.parameters.get("panels",6))));stagger=max(0.0,min(0.85,float(node.parameters.get("stagger",0.35))));reverse=1 if bool(node.parameters.get("reverse",False)) else 0
            ok=self._library.cutdeck_mask_panel_flip(out,w,h,ctypes.c_float(progress),panels,ctypes.c_float(stagger),ctypes.c_float(feather),reverse)
        elif gen == "diagonal":
            bands=max(2,min(24,int(node.parameters.get("bands",7))));stagger=max(0.0,min(0.85,float(node.parameters.get("stagger",0.35))));backslash=1 if str(node.parameters.get("slope","slash"))=="backslash" else 0
            ok=self._library.cutdeck_mask_diagonal(out,w,h,ctypes.c_float(progress),bands,ctypes.c_float(stagger),ctypes.c_float(feather),backslash)
        elif gen == "film_luma":
            scale=max(0.5,min(12.0,float(node.parameters.get("scale",3.0))));contrast=max(0.1,min(4.0,float(node.parameters.get("contrast",1.4))));invert=1 if bool(node.parameters.get("invert",False)) else 0
            ok=self._library.cutdeck_mask_film_luma(out,w,h,ctypes.c_float(progress),ctypes.c_float(feather),ctypes.c_float(scale),ctypes.c_float(contrast),program.random_seed,invert)
        elif gen == "noise":
            threshold=self._animated(node,"threshold",progress,progress)
            octaves=int(node.parameters.get("octaves",3))
            ok=self._library.cutdeck_mask_noise(out,w,h,ctypes.c_float(threshold),ctypes.c_float(feather),octaves,program.random_seed)
        else:
            ok=self._library.cutdeck_mask_linear(out,w,h,ctypes.c_float(progress),ctypes.c_float(feather),self._DIRECTIONS.get(str(node.parameters.get("direction","right")),0))
        if not ok: raise RuntimeError("Génération du masque C++ impossible.")
        return self._finalize(out)

    @staticmethod
    def _animated(node: Any, name: str, progress: float, default: float) -> float:
        value=node.parameters.get(name,default)
        easing: Any="smooth"; strength=1.70158
        if isinstance(value,Mapping) and "values" in value:
            easing=value.get("easing","smooth");strength=float(value.get("strength",strength));speed=max(0.1,min(4.0,float(value.get("speed",1.0))));progress=max(0.0,min(1.0,0.5+(float(progress)-0.5)*speed));value=value.get("values",())
        if not isinstance(value,(list,tuple)): return float(value)
        points=[float(x) for x in value]
        if not points:return float(default)
        if len(points)==1:return points[0]
        position=max(0.0,min(1.0,float(progress)))*(len(points)-1); index=min(len(points)-2,int(position)); local=position-index
        curve=easing[index] if isinstance(easing,(list,tuple)) and index<len(easing) else easing
        p=max(0.0,min(1.0,float(local)));kind=str(curve)
        if kind=="linear":eased=p
        elif kind=="ease_in":eased=p*p
        elif kind=="ease_out":eased=1.0-(1.0-p)*(1.0-p)
        elif kind in {"overshoot","back"}:
            c1=max(0.0,min(4.0,strength));c3=c1+1.0;q=p-1.0;eased=1.0+c3*q*q*q+c1*q*q
        elif kind=="bounce":
            n1,d1=7.5625,2.75
            if p<1.0/d1:eased=n1*p*p
            elif p<2.0/d1:q=p-1.5/d1;eased=n1*q*q+0.75
            elif p<2.5/d1:q=p-2.25/d1;eased=n1*q*q+0.9375
            else:q=p-2.625/d1;eased=n1*q*q+0.984375
        else:eased=_smootherstep(p)
        return points[index]+(points[index+1]-points[index])*eased

    def solid(self, width:int,height:int,color:tuple[int,int,int,int])->bytes:
        out=self._output(width*height*4); ok=self._library.cutdeck_solid_rgba(out,width,height,*color)
        if not ok: raise RuntimeError("Calque solide C++ impossible.")
        return self._finalize(out)

    def transform(self, frame:bytes, program:TransitionProgram,node:Any,progress:float)->bytes:
        rotation=max(-1440.0,min(1440.0,self._animated(node,"rotation",progress,0.0)));scale=max(0.02,min(20.0,self._animated(node,"scale",progress,1.0)));x=self._animated(node,"x",progress,0.0);y=self._animated(node,"y",progress,0.0)
        vectors={"left":(-1.0,0.0),"right":(1.0,0.0),"up":(0.0,-1.0),"down":(0.0,1.0)};vx,vy=vectors.get(str(node.parameters.get("direction","right")),(1.0,0.0));distance=self._animated(node,"distance",progress,0.0);motion_strength=max(0.0,min(3.0,self._animated(node,"motion_strength",progress,1.0)));x+=vx*distance*motion_strength;y+=vy*distance*motion_strength
        shake=max(0.0,min(0.25,self._animated(node,"shake",progress,0.0)))
        if shake>0.0:
            cycles=max(0.5,min(20.0,self._animated(node,"shake_cycles",progress,5.0)));phase=2.0*pi*cycles*progress;envelope=sin(pi*progress);x+=shake*envelope*(0.72*sin(phase)+0.28*sin(phase*2.13+0.7));y+=shake*envelope*(0.65*sin(phase*1.37+1.2)+0.35*sin(phase*2.71));rotation+=self._animated(node,"shake_rotation",progress,0.0)*envelope*sin(phase*1.61+0.35)
        x=max(-4.0,min(4.0,x))*program.width;y=max(-4.0,min(4.0,y))*program.height
        if abs(rotation)<=1e-6 and abs(scale-1.0)<=1e-6 and abs(x)<=0.01 and abs(y)<=0.01:
            return frame
        out=self._output(len(frame))
        if self._abi >= 4:
            border=self._BORDERS.get(str(node.parameters.get("border","stretch")),0);overscan=1 if bool(node.parameters.get("auto_overscan",False)) else 0
            ok=self._library.cutdeck_transform_rgba_ex(self._buffer(frame),out,program.width,program.height,ctypes.c_float(rotation),ctypes.c_float(scale),ctypes.c_float(x),ctypes.c_float(y),border,overscan)
        else:
            ok=self._library.cutdeck_transform_rgba(self._buffer(frame),out,program.width,program.height,ctypes.c_float(rotation),ctypes.c_float(scale),ctypes.c_float(x),ctypes.c_float(y))
        if not ok: raise RuntimeError("Transformation C++ impossible.")
        return self._finalize(out)

    def motion_blur(self, frame:bytes, program:TransitionProgram,node:Any,progress:float)->bytes:
        if self._abi < 4: raise RuntimeError("Le flou de mouvement exige l’ABI 4.")
        effect=str(node.parameters.get("effect","directional"));amount=max(0.0,self._animated(node,"amount",progress,0.0));samples=max(3,min(23,int(node.parameters.get("samples",11))));
        if effect != "directional":
            pixels = int(program.width) * int(program.height)
            if pixels >= 3840 * 2160:
                samples = min(samples, 7)
            elif pixels >= 1920 * 1080:
                samples = min(samples, 9)
            elif pixels >= 1280 * 720:
                samples = min(samples, 11)
            if samples % 2 == 0:
                samples = max(3, samples - 1)
        border=self._BORDERS.get(str(node.parameters.get("border","mirror")),1)
        if amount <= 0.0001:
            return frame
        out=self._output(len(frame))
        if effect == "directional":
            angles={"right":0.0,"down":90.0,"left":180.0,"up":-90.0};default_angle=angles.get(str(node.parameters.get("direction","right")),0.0);angle=max(-1440.0,min(1440.0,self._animated(node,"angle",progress,default_angle)))
            if self._abi >= 8:
                scratch=self._output(len(frame));ok=self._library.cutdeck_directional_blur_rgba_fast(self._buffer(frame),scratch,out,program.width,program.height,ctypes.c_float(amount),ctypes.c_float(angle),samples,border)
            else:
                ok=self._library.cutdeck_directional_blur_rgba(self._buffer(frame),out,program.width,program.height,ctypes.c_float(amount),ctypes.c_float(angle),samples,border)
        else:
            cx=self._animated(node,"center_x",progress,0.5);cy=self._animated(node,"center_y",progress,0.5);kind=self._RADIAL_BLURS.get(effect,0)
            pixels=int(program.width)*int(program.height); downsample=1
            if self._abi >= 8 and amount >= 0.12:
                if pixels >= 3840*2160: downsample=5 if amount < 0.35 else 8
                elif pixels >= 1920*1080: downsample=3 if amount < 0.35 else 5
                elif pixels >= 1280*720: downsample=2 if amount < 0.35 else 3
                elif pixels >= 960*540 and amount >= 0.35: downsample=2
            if self._abi >= 8 and downsample >= 2:
                # Once spatially reduced, seven temporal taps are sufficient;
                # the radial blur itself removes the high-frequency detail.
                samples=min(samples,7); samples=samples if samples&1 else max(3,samples-1)
                scratch=self._output(len(frame))
                ok=self._library.cutdeck_radial_blur_rgba_fast(self._buffer(frame),scratch,out,program.width,program.height,kind,ctypes.c_float(amount),ctypes.c_float(cx),ctypes.c_float(cy),samples,border,downsample)
            else:
                ok=self._library.cutdeck_radial_blur_rgba(self._buffer(frame),out,program.width,program.height,kind,ctypes.c_float(amount),ctypes.c_float(cx),ctypes.c_float(cy),samples,border)
        if not ok: raise RuntimeError("Flou de mouvement C++ impossible.")
        return self._finalize(out)

    def color_grade(self, frame:bytes, program:TransitionProgram,node:Any,progress:float)->bytes:
        if self._abi < 4: raise RuntimeError("L’étalonnage de transition exige l’ABI 4.")
        exposure=self._animated(node,"exposure",progress,0.0);temperature=self._animated(node,"temperature",progress,0.0);tint=self._animated(node,"tint",progress,0.0);saturation=self._animated(node,"saturation",progress,1.0);contrast=self._animated(node,"contrast",progress,1.0)
        if abs(exposure)<=1e-6 and abs(temperature)<=1e-6 and abs(tint)<=1e-6 and abs(saturation-1.0)<=1e-6 and abs(contrast-1.0)<=1e-6:
            return frame
        out=self._output(len(frame));ok=self._library.cutdeck_color_grade_rgba(self._buffer(frame),out,program.width,program.height,ctypes.c_float(exposure),ctypes.c_float(temperature),ctypes.c_float(tint),ctypes.c_float(saturation),ctypes.c_float(contrast))
        if not ok: raise RuntimeError("Étalonnage de transition C++ impossible.")
        return self._finalize(out)

    def light_gradient(self, program:TransitionProgram,node:Any,progress:float)->bytes:
        if self._abi < 4: raise RuntimeError("Le dégradé lumineux exige l’ABI 4.")
        out=self._output(program.width*program.height*4);color=_parse_rgba_color(node.parameters.get("color","#ffffff"));style=str(node.parameters.get("style","linear"))
        if style in self._LIGHT_STYLES:
            if self._abi < 6: raise RuntimeError("Cette texture lumineuse exige le moteur natif ABI 6.")
            ok=self._library.cutdeck_light_texture_rgba(out,program.width,program.height,ctypes.c_float(progress),self._LIGHT_STYLES[style],ctypes.c_float(self._animated(node,"intensity",progress,1.0)),ctypes.c_float(self._animated(node,"scale",progress,1.0)),ctypes.c_float(self._animated(node,"softness",progress,0.18)),program.random_seed,*color)
        else:
            angle=max(-1440.0,min(1440.0,self._animated(node,"angle",progress,0.0)));ok=self._library.cutdeck_light_gradient_rgba(out,program.width,program.height,ctypes.c_float(progress),ctypes.c_float(angle),ctypes.c_float(self._animated(node,"width",progress,0.18)),ctypes.c_float(self._animated(node,"softness",progress,0.12)),ctypes.c_float(self._animated(node,"intensity",progress,1.0)),*color)
        if not ok: raise RuntimeError("Dégradé lumineux C++ impossible.")
        return self._finalize(out)

    def deform(self, frame:bytes, program:TransitionProgram,node:Any,progress:float)->bytes:
        out=self._output(len(frame)); effect=self._DEFORM.get(str(node.parameters.get("effect","ripple")),2); ok=self._library.cutdeck_deform_rgba(self._buffer(frame),out,program.width,program.height,effect,ctypes.c_float(progress),ctypes.c_float(self._animated(node,"center_x",progress,0.5)),ctypes.c_float(self._animated(node,"center_y",progress,0.5)),ctypes.c_float(self._animated(node,"strength",progress,1.0)),ctypes.c_float(max(0.05,self._animated(node,"zoom",progress,1.0))),ctypes.c_float(self._animated(node,"turns",progress,1.0)))
        if not ok: raise RuntimeError("Déformation C++ impossible.")
        return self._finalize(out)

    def shader(self, frame:bytes,width:int,height:int,node:Any,progress:float)->bytes:
        effect=str(node.parameters.get("effect","vignette_glow")); amount=max(0.0,self._animated(node,"amount",progress,0.5))
        if amount <= 0.0001:
            return frame
        if effect == "bloom":
            blurred=self.blur_frame(frame,width,height,max(1,round(amount*18))); out=self._output(len(frame)); ok=self._library.cutdeck_bloom_combine_rgba(self._buffer(frame),self._buffer(blurred),out,width,height,ctypes.c_float(amount))
        else:
            out=self._output(len(frame)); ok=self._library.cutdeck_shader_rgba(self._buffer(frame),out,width,height,self._SHADERS.get(effect,2),ctypes.c_float(amount))
        if not ok: raise RuntimeError("Shader C++ impossible.")
        return self._finalize(out)

    def sprite(self, base:bytes, program:TransitionProgram,node:Any,progress:float, asset:Any)->bytes:
        rgba=bytes(getattr(asset,"rgba",asset)); sw=int(getattr(asset,"width",program.width)); sh=int(getattr(asset,"height",program.height));
        if len(rgba)!=sw*sh*4: raise ValueError("Sprite RGBA invalide.")
        motion=str(node.parameters.get("motion", ""))
        if motion == "mouse_bite":
            p=max(0.0,min(1.0,float(progress)))
            # Reproduce the authored Studio mouse path: the mouth leads the
            # bite trail, with one slow arc and a smaller chewing bob.
            scale=max(0.02,self._animated(node,"scale",p,1.0))
            sprite_ratio=(sw*scale)/max(1.0,float(program.width))
            x=1.0+0.62*sprite_ratio-(1.0+1.24*sprite_ratio)*p
            y=0.50+0.16*sin(4.2*pi*p)+0.018*sin(18.0*pi*p)*sin(pi*p)
            rotation=-4.0+8.0*sin(pi*p)
            opacity=min(1.0,max(0.0,min(p/0.06,(1.0-p)/0.06)))
        else:
            x=self._animated(node,"x",progress,0.5); y=self._animated(node,"y",progress,0.5)
            scale=max(0.02,self._animated(node,"scale",progress,1.0))
            rotation=self._animated(node,"rotation",progress,0.0)
            opacity=self._animated(node,"opacity",progress,1.0)
        if opacity <= 0.0001:
            return base
        out=self._output(len(base)); ok=self._library.cutdeck_sprite_rgba(self._buffer(base),self._buffer(rgba),out,program.width,program.height,sw,sh,ctypes.c_float(x),ctypes.c_float(y),ctypes.c_float(scale),ctypes.c_float(rotation),ctypes.c_float(opacity),self._BLEND_MODES.get(str(node.parameters.get("blend_mode","normal")),0))
        if not ok: raise RuntimeError("Sprite C++ impossible.")
        return self._finalize(out)

    def particles(self, base:bytes, program:TransitionProgram,node:Any,progress:float)->bytes:
        colors=[]
        for value in node.parameters.get("colors",["#ffffff"]):
            text=str(value).strip().lstrip("#"); text=(text+"ff") if len(text)==6 else text
            try: colors.extend(int(text[i:i+2],16) for i in range(0,8,2))
            except ValueError: colors.extend((255,255,255,255))
        if not colors: colors=[255,255,255,255]
        colorbuf=(ctypes.c_uint8*len(colors))(*colors); count=max(0,min(500,int(node.parameters.get("count",60)))); size=max(1,round(float(node.parameters.get("size",0.015))*min(program.width,program.height))); out=self._output(len(base)); ok=self._library.cutdeck_particles_rgba(self._buffer(base),out,program.width,program.height,ctypes.c_float(progress),count,size,ctypes.c_float(float(node.parameters.get("gravity",0.6))),program.random_seed,colorbuf,len(colors)//4)
        if not ok: raise RuntimeError("Particules C++ impossibles.")
        return self._finalize(out)

    def render(self, program: TransitionProgram, frame_a: bytes, frame_b: bytes, progress: float, *, assets: dict[str, Any] | None = None) -> bytes:
        del assets
        _validate_frames(program, frame_a, frame_b)
        p=max(0.0,min(1.0,float(progress)))
        if p<=0.0:return bytes(frame_a)
        if p>=1.0:return bytes(frame_b)
        if program.transition_kind == "lens_blur":
            radius=round(22*sin(pi*p)); a=self.blur_frame(frame_a,program.width,program.height,radius); b=self.blur_frame(frame_b,program.width,program.height,radius); amount=round(_smootherstep(p)*255); return self._blend(a,b,bytes([amount])*(program.width*program.height),program.width,program.height)
        if program.transition_kind == "studio_mouse_bite":
            class _N: parameters={"generator":"mouse_bites"}
            return self._blend(frame_a,frame_b,self.mask(program,_N(),p),program.width,program.height)
        amount=round(_smootherstep(p)*255); return self._blend(frame_a,frame_b,bytes([amount])*(program.width*program.height),program.width,program.height)


class OpenCVTransitionCompositor(TransitionCompositor):
    """Native C++ fallback provided by the OpenCV wheel already used by Cuvio."""

    def __init__(self) -> None:
        import cv2  # type: ignore
        import numpy as np
        self._cv2 = cv2
        self._np = np
        try:
            self._gpu = bool(cv2.ocl.haveOpenCL())
            if self._gpu:
                cv2.ocl.setUseOpenCL(True)
                self._gpu = bool(cv2.ocl.useOpenCL())
        except (AttributeError, cv2.error):
            self._gpu = False

    @property
    def capabilities(self) -> CompositorCapabilities:
        return CompositorCapabilities(
            backend="opencv_cpp",
            native=True,
            gpu=self._gpu,
            offscreen=True,
            deterministic=True,
            gpu_scope=("opencv_primitive" if self._gpu else "none"),
            detail=str(getattr(self._cv2, "__version__", "inconnue")),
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
        del assets
        _validate_frames(program, frame_a, frame_b)
        p = max(0.0, min(1.0, float(progress)))
        if p <= 0.0:
            return bytes(frame_a)
        if p >= 1.0:
            return bytes(frame_b)
        np = self._np
        shape = (program.height, program.width, 4)
        a = np.frombuffer(frame_a, dtype=np.uint8).reshape(shape)
        b = np.frombuffer(frame_b, dtype=np.uint8).reshape(shape)
        if program.transition_kind == "lens_blur":
            radius = max(1, round(22 * sin(pi * p)))
            kernel = radius * 2 + 1
            if self._gpu:
                gpu_a = self._cv2.GaussianBlur(self._cv2.UMat(a), (kernel, kernel), 0)
                gpu_b = self._cv2.GaussianBlur(self._cv2.UMat(b), (kernel, kernel), 0)
                mixed = self._cv2.addWeighted(
                    gpu_a, 1.0 - _smootherstep(p), gpu_b, _smootherstep(p), 0.0
                )
                return mixed.get().astype(np.uint8).tobytes()
            a = self._cv2.GaussianBlur(a, (kernel, kernel), 0)
            b = self._cv2.GaussianBlur(b, (kernel, kernel), 0)
            mask = np.full((program.height, program.width, 1), _smootherstep(p))
        elif program.transition_kind == "studio_mouse_bite":
            rows = np.arange(program.height, dtype=np.uint32)
            noise = rows ^ np.uint32(program.random_seed)
            noise ^= noise >> np.uint32(16)
            noise *= np.uint32(0x7FEB352D)
            noise ^= noise >> np.uint32(15)
            wobble = ((noise & 1023).astype(np.float32) / 1023.0 - 0.5) * program.width * 0.075
            boundary = program.width * (1.08 - 1.16 * p) + wobble[:, None]
            x = np.arange(program.width, dtype=np.float32)[None, :]
            soft = max(1.0, program.width * 0.012)
            mask = np.clip((x - boundary) / soft + 0.5, 0.0, 1.0)[..., None]
        else:
            mask = np.full((program.height, program.width, 1), _smootherstep(p))
        result = a.astype(np.float32) * (1.0 - mask) + b.astype(np.float32) * mask
        return np.clip(result + 0.5, 0, 255).astype(np.uint8).tobytes()


class ReferenceTransitionCompositor(TransitionCompositor):
    """Dependency-free deterministic safety net; intentionally not real-time."""

    @property
    def capabilities(self) -> CompositorCapabilities:
        return CompositorCapabilities(
            backend="python_reference",
            native=False,
            gpu=False,
            offscreen=True,
            deterministic=True,
            detail="repli de sécurité",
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
        del assets
        _validate_frames(program, frame_a, frame_b)
        p = max(0.0, min(1.0, float(progress)))
        if p <= 0.0:
            return bytes(frame_a)
        if p >= 1.0:
            return bytes(frame_b)
        amount = _smootherstep(p)
        if program.transition_kind == "studio_mouse_bite":
            mask = _reference_mouse_mask(program, p)
        else:
            mask = [amount] * (program.width * program.height)
        output = bytearray(len(frame_a))
        for pixel, blend in enumerate(mask):
            inverse = 1.0 - blend
            offset = pixel * 4
            for channel in range(4):
                output[offset + channel] = round(
                    frame_a[offset + channel] * inverse + frame_b[offset + channel] * blend
                )
        return bytes(output)


def _reference_mouse_mask(program: TransitionProgram, progress: float) -> list[float]:
    result: list[float] = []
    boundary_base = program.width * (1.08 - 1.16 * progress)
    soft = max(1.0, program.width * 0.012)
    for y in range(program.height):
        value = (program.random_seed ^ (y * 0x9E3779B9)) & 0xFFFFFFFF
        value ^= value >> 16
        value = (value * 0x7FEB352D) & 0xFFFFFFFF
        value ^= value >> 15
        wobble = ((value & 1023) / 1023.0 - 0.5) * program.width * 0.075
        boundary = boundary_base + wobble
        for x in range(program.width):
            result.append(max(0.0, min(1.0, (x - boundary) / soft + 0.5)))
    return result


def _native_library_candidates() -> tuple[Path, ...]:
    root = Path(__file__).resolve().parents[4]
    override = os.environ.get("CUVIO_TRANSITION_NATIVE_LIBRARY", "").strip()
    names = (
        "cutdeck_transition_compositor.dll",
        "libcutdeck_transition_compositor.so",
        "libcutdeck_transition_compositor.dylib",
    )
    paths = [Path(override)] if override else []
    paths.extend(root / "resources" / "native" / name for name in names)
    return tuple(paths)


def create_transition_compositor() -> TransitionCompositor:
    primitive: TransitionCompositor | None = None
    for candidate in _native_library_candidates():
        if candidate.is_file():
            try:
                primitive = NativeLibraryCompositor(candidate)
                break
            except (OSError, RuntimeError):
                pass
    if primitive is None:
        try:
            primitive = OpenCVTransitionCompositor()
        except (ImportError, OSError):
            primitive = ReferenceTransitionCompositor()
    try:
        from .creative_compositor import CreativeGraphCompositor
        return CreativeGraphCompositor(primitive)
    except ImportError:
        return primitive
