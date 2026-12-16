from __future__ import annotations

from dataclasses import dataclass


MIN_TITLE_ANIMATION_SPEED_PERCENT = 25
MAX_TITLE_ANIMATION_SPEED_PERCENT = 400
MAX_TITLE_ANIMATION_REPETITIONS = 8


@dataclass(frozen=True, slots=True)
class TitleAnimationDefinition:
    effect_id: str
    label: str
    category: str
    default_duration_frames: int
    description: str
    directions: tuple[str, ...] = ()
    default_direction: str = ""


TITLE_ANIMATION_CATALOG: tuple[TitleAnimationDefinition, ...] = (
    TitleAnimationDefinition("fade_in", "Fade In", "entry", 12, "Apparition progressive"),
    TitleAnimationDefinition(
        "slide_in", "Slide In", "entry", 14, "Arrivée directionnelle",
        ("left", "right", "up", "down"), "left",
    ),
    TitleAnimationDefinition("zoom_in", "Zoom In", "entry", 14, "Zoom sobre avec fondu"),
    TitleAnimationDefinition("pop", "Pop", "entry", 16, "Agrandissement avec léger dépassement"),
    TitleAnimationDefinition("rise_settle", "Rise & Settle", "entry", 16, "Levée douce depuis le bas"),
    TitleAnimationDefinition(
        "reveal", "Reveal", "entry", 14, "Révélation horizontale",
        ("left", "right"), "left",
    ),
    TitleAnimationDefinition("fade_out", "Fade Out", "exit", 12, "Disparition progressive"),
    TitleAnimationDefinition(
        "slide_out", "Slide Out", "exit", 14, "Sortie directionnelle",
        ("left", "right", "up", "down"), "right",
    ),
    TitleAnimationDefinition("zoom_out", "Zoom Out", "exit", 14, "Réduction avec fondu"),
    TitleAnimationDefinition(
        "wipe_out", "Wipe Out", "exit", 14, "Fermeture horizontale",
        ("left", "right"), "right",
    ),
    TitleAnimationDefinition("pulse", "Pulse", "accent", 16, "Pulsation courte et discrète"),
    TitleAnimationDefinition("breathing", "Breathing", "accent", 50, "Respiration lente de l’échelle"),
    TitleAnimationDefinition("drop_in", "Drop In", "entry", 18, "Chute courte avec amortissement"),
    TitleAnimationDefinition("bounce_in", "Bounce In", "entry", 20, "Entrée avec rebond contrôlé"),
    TitleAnimationDefinition(
        "whip_in", "Whip In", "entry", 12, "Entrée rapide avec traînée directionnelle",
        ("left", "right", "up", "down"), "left",
    ),
    TitleAnimationDefinition(
        "spin_in", "Spin In", "entry", 16, "Rotation courte avec zoom et fondu",
        ("left", "right"), "right",
    ),
    TitleAnimationDefinition(
        "blur_in", "Blur In", "entry", 16, "Mise au point progressive",
        ("left", "right", "up", "down"), "right",
    ),
    TitleAnimationDefinition("elastic_in", "Elastic In", "entry", 22, "Échelle élastique amortie"),
    TitleAnimationDefinition("drop_out", "Drop Out", "exit", 16, "Chute de sortie accélérée"),
    TitleAnimationDefinition("bounce_out", "Bounce Out", "exit", 18, "Sortie avec impulsion et rebond"),
    TitleAnimationDefinition(
        "whip_out", "Whip Out", "exit", 12, "Sortie rapide avec traînée directionnelle",
        ("left", "right", "up", "down"), "right",
    ),
    TitleAnimationDefinition(
        "spin_out", "Spin Out", "exit", 16, "Rotation courte avec réduction et fondu",
        ("left", "right"), "right",
    ),
    TitleAnimationDefinition(
        "blur_out", "Blur Out", "exit", 16, "Perte de netteté progressive",
        ("left", "right", "up", "down"), "right",
    ),
    TitleAnimationDefinition("impact", "Impact", "accent", 14, "Impact bref et discret"),
    TitleAnimationDefinition("typewriter", "Typewriter", "entry", 36, "Apparition par graphème réel"),
    TitleAnimationDefinition(
        "swing", "Swing", "entry", 22, "Balancement amorti autour d’un ancrage",
        ("top_left", "top_center", "top_right"), "top_center",
    ),
    TitleAnimationDefinition(
        "flip_in", "Flip In", "entry", 18, "Retournement perspectif d’entrée",
        ("left", "right"), "right",
    ),
    TitleAnimationDefinition(
        "spiral_in", "Spiral In", "entry", 24, "Arc circulaire court et contrôlé",
        ("clockwise", "counterclockwise"), "clockwise",
    ),
    TitleAnimationDefinition("word_bounce", "Word Bounce", "entry", 28, "Rebond décalé mot par mot"),
    TitleAnimationDefinition(
        "flip_out", "Flip Out", "exit", 18, "Retournement perspectif de sortie",
        ("left", "right"), "right",
    ),
    TitleAnimationDefinition(
        "spiral_out", "Spiral Out", "exit", 24, "Arc circulaire court de sortie",
        ("clockwise", "counterclockwise"), "clockwise",
    ),
    TitleAnimationDefinition("shake", "Shake", "accent", 14, "Secousse déterministe amortie"),
    TitleAnimationDefinition("wobble", "Wobble", "accent", 24, "Oscillation secondaire amortie"),
    TitleAnimationDefinition("rubber_band", "Rubber Band", "accent", 20, "Étirement élastique contenu"),
    # V0.12.4
    TitleAnimationDefinition(
        "letter_fade", "Lettre par lettre", "entry", 30,
        "Chaque lettre apparaît à son tour (délai réglable)",
    ),
)

TITLE_ANIMATION_BY_ID = {
    definition.effect_id: definition for definition in TITLE_ANIMATION_CATALOG
}


def title_animations_for_category(category: str) -> tuple[TitleAnimationDefinition, ...]:
    normalized = str(category).lower().strip()
    return tuple(
        definition
        for definition in TITLE_ANIMATION_CATALOG
        if definition.category == normalized
    )


def title_animation_definition(effect_id: str) -> TitleAnimationDefinition | None:
    return TITLE_ANIMATION_BY_ID.get(str(effect_id).lower().strip())


def normalized_title_animation_speed(value: object) -> int:
    """Return a safe, user-facing playback speed percentage."""

    try:
        speed = int(round(float(value)))
    except (TypeError, ValueError, OverflowError):
        speed = 100
    return max(
        MIN_TITLE_ANIMATION_SPEED_PERCENT,
        min(MAX_TITLE_ANIMATION_SPEED_PERCENT, speed),
    )


def normalized_title_animation_repetitions(value: object) -> int:
    """Return the bounded number of accent cycles requested by the user."""

    try:
        repetitions = int(round(float(value)))
    except (TypeError, ValueError, OverflowError):
        repetitions = 1
    return max(1, min(MAX_TITLE_ANIMATION_REPETITIONS, repetitions))


def title_animation_duration_frames(
    definition: TitleAnimationDefinition,
    speed_percent: object = 100,
    repetitions: object = 1,
) -> int:
    """Translate clear speed/repetition controls to the existing frame contract.

    The project continues to store an integer frame duration, so old readers
    and old projects remain valid. Repetitions are meaningful for Accent
    animations only; Entry and Exit always execute once.
    """

    speed = normalized_title_animation_speed(speed_percent)
    count = (
        normalized_title_animation_repetitions(repetitions)
        if definition.category == "accent"
        else 1
    )
    return max(1, min(600, round(definition.default_duration_frames * count * 100 / speed)))


def inferred_title_animation_speed(
    definition: TitleAnimationDefinition,
    duration_frames: object,
    repetitions: object = 1,
) -> int:
    """Infer a gallery speed for legacy slots that only stored frame counts."""

    try:
        duration = max(1, int(duration_frames))
    except (TypeError, ValueError, OverflowError):
        duration = definition.default_duration_frames
    count = (
        normalized_title_animation_repetitions(repetitions)
        if definition.category == "accent"
        else 1
    )
    return normalized_title_animation_speed(
        definition.default_duration_frames * count * 100 / duration
    )


def letter_fade_duration_frames(text: str, delay_s: float, fps_numerator: int,
                                fps_denominator: int, fade_s: float = 0.2) -> int:
    """V0.12.4 : durée de « Lettre par lettre » (délai × lettres + fondu)."""

    from math import ceil

    from cuvio.core.text_segmentation import split_graphemes

    letters = sum(1 for cluster in split_graphemes(text or "") if not cluster.isspace())
    delay = max(0.01, min(5.0, float(delay_s)))
    fps = max(1.0, int(fps_numerator) / max(1, int(fps_denominator)))
    return max(2, int(ceil((delay * max(0, letters - 1) + fade_s) * fps)))
