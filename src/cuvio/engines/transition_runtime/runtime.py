from __future__ import annotations

"""Shared entry point consumed by Cuvio preview and export."""

from dataclasses import dataclass
import hashlib
from pathlib import Path
from typing import Mapping, Any

from .cache import TransitionFrameCache
from .compositor import TransitionCompositor, create_transition_compositor
from .program import TransitionProgram, compile_transition_program


@dataclass(slots=True)
class TransitionRuntime:
    compositor: TransitionCompositor
    cache: TransitionFrameCache | None = None

    @classmethod
    def create(cls, cache_root: str | Path | None = None) -> "TransitionRuntime":
        cache = TransitionFrameCache(cache_root) if cache_root is not None else None
        return cls(create_transition_compositor(), cache)

    @property
    def backend_name(self) -> str:
        return self.compositor.capabilities.backend

    def compile(
        self,
        kind: str,
        width: int,
        height: int,
        *,
        parameters: Mapping[str, Any] | None = None,
        random_seed: int = 0,
    ) -> TransitionProgram:
        return compile_transition_program(
            kind, width, height, parameters=parameters, random_seed=random_seed
        )

    def render_frame(
        self,
        program: TransitionProgram,
        frame_a: bytes,
        frame_b: bytes,
        *,
        frame_index: int,
        frame_count: int,
        source_a_identity: str = "",
        source_b_identity: str = "",
        assets: dict[str, Any] | None = None,
        use_cache: bool = True,
    ) -> bytes:
        count = max(2, int(frame_count))
        index = max(0, min(count - 1, int(frame_index)))
        progress = index / (count - 1)
        expected = program.width * program.height * 4
        if len(frame_a) != expected or len(frame_b) != expected:
            raise ValueError(
                "Buffers RGBA de transition invalides : "
                f"{len(frame_a)}/{len(frame_b)} octets reçus, {expected} attendus."
            )
        # V0.4.5.32: endpoints are part of the renderer contract, not an
        # approximation produced by an effect. Return them before hashing,
        # asset fingerprinting or disk-cache access. Besides making A/B exact
        # even if a future package is malformed internally, this removes two
        # unnecessary cache operations for every transition playback/export.
        if index == 0:
            return frame_a
        if index == count - 1:
            return frame_b

        cache_key = ""
        if self.cache is not None and use_cache:
            a_identity = source_a_identity or hashlib.sha256(frame_a).hexdigest()
            b_identity = source_b_identity or hashlib.sha256(frame_b).hexdigest()
            cache_key = self.cache.key(
                program,
                source_a_identity=a_identity,
                source_b_identity=b_identity,
                frame_index=index,
                frame_count=count,
                assets_identity=_assets_identity(assets),
            )
            with self.cache.key_lock(cache_key):
                # Hot cache reads no longer create/delete a .use marker on
                # disk. If pruning wins a race, get() simply returns a miss and
                # the deterministic frame is regenerated. Leases are retained
                # only while producing/publishing a missing entry.
                cached = self.cache.get(cache_key, expected_bytes=expected)
                if cached is not None:
                    return cached
                with self.cache.lease(cache_key):
                    # A second process may have published the same content
                    # between our first miss and the lease creation.
                    cached = self.cache.get(cache_key, expected_bytes=expected)
                    if cached is not None:
                        return cached
                    rendered = self.compositor.render(
                        program, frame_a, frame_b, progress, assets=assets
                    )
                    if len(rendered) != expected:
                        raise RuntimeError(
                            "Le compositeur de transition a renvoyé une frame RGBA incomplète."
                        )
                    self.cache.put(cache_key, rendered)
                    return rendered
        rendered = self.compositor.render(program, frame_a, frame_b, progress, assets=assets)
        if len(rendered) != expected:
            raise RuntimeError("Le compositeur de transition a renvoyé une frame RGBA incomplète.")
        return rendered

    def alpha_over(self, base: bytes, overlay: bytes, width: int, height: int) -> bytes:
        """Composite an RGBA upper layer with the same native backend as transitions."""
        compositor = self.compositor
        method = getattr(compositor, "alpha_over", None)
        if callable(method):
            return method(base, overlay, int(width), int(height))
        # Dependency-free safety net. This path is exceptional; normal Cuvio
        # installations expose alpha_over through the native creative backend.
        expected = int(width) * int(height) * 4
        if len(base) != expected or len(overlay) != expected:
            raise ValueError("Buffers RGBA incompatibles avec la composition de calques.")
        out = bytearray(expected)
        for offset in range(0, expected, 4):
            sa = overlay[offset + 3] / 255.0
            da = base[offset + 3] / 255.0
            oa = sa + da * (1.0 - sa)
            if oa <= 1e-9:
                out[offset:offset+4] = b"\x00\x00\x00\x00"
                continue
            for channel in range(3):
                value = (overlay[offset+channel] * sa + base[offset+channel] * da * (1.0-sa)) / oa
                out[offset+channel] = max(0, min(255, round(value)))
            out[offset+3] = max(0, min(255, round(oa*255.0)))
        return bytes(out)


def _assets_identity(assets: dict[str, Any] | None) -> str:
    if not assets:
        return ""
    digest = hashlib.sha256()
    for name, asset in sorted(assets.items()):
        digest.update(str(name).encode("utf-8"))
        identity = getattr(asset, "identity", "")
        if identity:
            digest.update(str(identity).encode("ascii"))
            continue
        digest.update(str(getattr(asset, "width", "")).encode("ascii"))
        digest.update(str(getattr(asset, "height", "")).encode("ascii"))
        value = getattr(asset, "rgba", asset)
        digest.update(hashlib.sha256(bytes(value)).digest())
    return digest.hexdigest()
