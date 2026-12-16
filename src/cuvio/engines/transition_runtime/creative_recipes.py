from __future__ import annotations

"""Proof recipes for the V0.4.5.16 creative graph.

They use only public graph nodes. None requires a new branch in preview or
export, which is the architectural guarantee this milestone is meant to prove.
"""

from .program import TransitionProgram, TransitionProgramBuilder


def creative_spiral_program(
    width: int, height: int, *, seed: int = 0
) -> TransitionProgram:
    return (
        TransitionProgramBuilder("creative_spiral_v2", width, height, random_seed=seed)
        .node("a", "source_a")
        .node("b", "source_b")
        .node(
            "spiral_a", "deformation", "a", effect="spiral",
            turns=[0.0, 1.35], strength=[0.0, 1.0], zoom=[1.0, 0.72], direction=1,
        )
        .node(
            "spiral_b", "deformation", "b", effect="spiral",
            turns=[-1.35, 0.0], strength=[1.0, 0.0], zoom=[0.72, 1.0], direction=-1,
        )
        .node("portal", "procedural_mask", generator="circle", radius=[0.0, 0.78], feather=0.06)
        .node("mix", "blend", "spiral_a", "spiral_b", "portal", mode="normal")
        .node("glow", "shader", "mix", effect="vignette_glow", amount=[0.0, 0.65, 0.0])
        .node("out", "output", "glow")
        .build("out")
    )


def creative_confetti_program(
    width: int, height: int, *, seed: int = 0
) -> TransitionProgram:
    return (
        TransitionProgramBuilder("creative_confetti_v2", width, height, random_seed=seed)
        .node("a", "source_a")
        .node("b", "source_b")
        .node("wipe", "procedural_mask", generator="linear", direction="down", feather=0.10)
        .node("mix", "blend", "a", "b", "wipe", mode="normal")
        .node(
            "confetti", "particles", "mix", particle="confetti", count=90,
            colors=["#ffcf33", "#ff4f87", "#49d6ff", "#8cff66"],
            size=0.018, gravity=0.72, spread=1.0,
        )
        .node("out", "output", "confetti")
        .build("out")
    )


def creative_balloon_program(
    width: int, height: int, *, seed: int = 0
) -> TransitionProgram:
    """A sprite recipe proving a future balloon asset needs no core change."""

    return (
        TransitionProgramBuilder("creative_balloon_v2", width, height, random_seed=seed)
        .node("a", "source_a")
        .node("b", "source_b")
        .node("sky", "procedural_mask", generator="linear", direction="up", feather=0.14)
        .node("mix", "blend", "a", "b", "sky", mode="normal")
        .node(
            "balloon", "sprite", "mix", asset="balloon", x=[-0.2, 1.2],
            y=[0.78, 0.12], scale=[0.55, 1.0], rotation=[-8.0, 7.0],
            opacity=[0.0, 1.0, 1.0, 0.0], blend_mode="screen",
        )
        .node("out", "output", "balloon")
        .build("out")
    )
