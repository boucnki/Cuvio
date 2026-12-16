from __future__ import annotations

from dataclasses import dataclass

from cuvio.core.transition_contract import canonical_transition_frame_count


@dataclass(frozen=True, slots=True)
class TransitionFrameClock:
    """Frame-aware local clock used by procedural transitions.

    FFmpeg emits frames whose timestamps are strictly lower than a stream's
    duration.  Dividing ``t`` by the nominal duration therefore never reaches
    one on the last rendered frame.  When the transition overlay disappears,
    that unfinished animation creates a visible jump.  This clock maps the
    first emitted frame to 0 and the last emitted frame to 1 instead.
    """

    duration_us: int
    fps_numerator: int
    fps_denominator: int

    @classmethod
    def from_ffmpeg(cls, duration_us: int, fps: str) -> "TransitionFrameClock":
        try:
            numerator_text, denominator_text = str(fps).split("/", 1)
            numerator = max(1, int(numerator_text))
            denominator = max(1, int(denominator_text))
        except (TypeError, ValueError):
            numerator, denominator = 25, 1
        return cls(max(1, int(duration_us)), numerator, denominator)

    @property
    def render_seconds(self) -> float:
        return self.duration_us / 1_000_000

    @property
    def frame_count(self) -> int:
        # V0.4.5.22: legacy procedural FFmpeg expressions share the exact same
        # half-open count as the native V2 runtime.
        return canonical_transition_frame_count(
            self.duration_us, self.fps_numerator, self.fps_denominator
        )

    @property
    def final_frame_seconds(self) -> float:
        return (
            (self.frame_count - 1)
            * self.fps_denominator
            / self.fps_numerator
        )

    def linear_progress(self, symbol: str) -> str:
        return f"clip({symbol}/{self.final_frame_seconds:.9f},0,1)"

    def eased_progress(
        self,
        symbol: str,
        easing: str,
        *,
        acceleration: float = 50.0,
        deceleration: float = 50.0,
    ) -> str:
        local = self.linear_progress(symbol)
        if easing == "linear":
            return local
        if easing == "ease_in":
            return f"pow({local},2)"
        if easing == "ease_out":
            return f"(1-pow(1-({local}),2))"
        if easing == "custom":
            accel_power = 1.0 + 2.0 * max(0.0, min(100.0, acceleration)) / 100.0
            decel_power = 1.0 + 2.0 * max(0.0, min(100.0, deceleration)) / 100.0
            return (
                f"if(lt({local},0.5),"
                f"0.5*pow(2*({local}),{accel_power:.4f}),"
                f"1-0.5*pow(2*(1-({local})),{decel_power:.4f}))"
            )
        return f"(6*pow({local},5)-15*pow({local},4)+10*pow({local},3))"


@dataclass(frozen=True, slots=True)
class ProceduralRenderWindow:
    """Local rendering window for one uninterrupted transition program.

    A live-preview request may begin in the middle of a transition.  The old
    renderer represented that situation twice: it advanced the live layer and
    then shifted the complete composition to a negative timestamp.  Filters
    with their own frame counter consequently advanced twice.  This object
    turns the preview origin into one frame phase shared by every primitive.
    """

    clock: TransitionFrameClock
    local_start_us: int
    phase_frames: int

    @classmethod
    def from_ffmpeg(
        cls,
        local_start_us: int,
        duration_us: int,
        fps: str,
        *,
        preview_origin_us: int = 0,
    ) -> "ProceduralRenderWindow":
        clock = TransitionFrameClock.from_ffmpeg(duration_us, fps)
        local_start = int(local_start_us)
        phase_frames = 0
        if local_start < 0:
            origin_us = max(0, int(preview_origin_us))
            global_start_us = max(0, origin_us + local_start)
            scale = 1_000_000 * clock.fps_denominator

            def frame_tick(value_us: int) -> int:
                # Floor into the same half-open frame buckets used by native
                # playback. Nearest rounding could move a seek one frame ahead
                # and then backwards around a half-frame boundary.
                return max(0, int(value_us)) * clock.fps_numerator // scale

            if origin_us:
                phase_frames = frame_tick(origin_us) - frame_tick(global_start_us)
            else:
                phase_frames = frame_tick(-local_start)
        phase_frames = max(0, min(clock.frame_count - 1, int(phase_frames)))
        return cls(clock, local_start, phase_frames)

    @property
    def phase_seconds(self) -> float:
        return (
            self.phase_frames
            * self.clock.fps_denominator
            / self.clock.fps_numerator
        )

    @property
    def placement_us(self) -> int:
        return max(0, self.local_start_us)

    @property
    def remaining_frames(self) -> int:
        return max(1, self.clock.frame_count - self.phase_frames)

    @property
    def render_seconds(self) -> float:
        return (
            self.remaining_frames
            * self.clock.fps_denominator
            / self.clock.fps_numerator
        )

    def time_symbol(self, symbol: str) -> str:
        if not self.phase_frames:
            return symbol
        return f"({symbol}+{self.phase_seconds:.9f})"

    def frame_time_symbol(self, counter: str = "on") -> str:
        return (
            f"(({counter}+{self.phase_frames})*"
            f"{self.clock.fps_denominator}/{self.clock.fps_numerator})"
        )
