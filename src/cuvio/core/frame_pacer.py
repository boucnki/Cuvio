from __future__ import annotations

from dataclasses import dataclass


@dataclass(slots=True)
class SequentialFramePacer:
    """Choisit QUAND présenter l'image suivante, d'après l'horloge de lecture.

    V0.11.0 — les diagnostics de Clément montraient 21 à 28 i/s affichées sur
    une séquence à 30 i/s alors que le décodeur avait 192 images d'avance.
    Cause : la cadence avait sa propre minuterie (une période après l'image
    précédente) et l'image était choisie par l'horloge audio, avec une marge
    d'une demi-image dans les deux sens.  Sous Windows la minuterie arrive par
    paliers de 15,6 ms et l'horloge audio fait de petits arrêts : l'image due
    tombait tantôt « pas encore due » (raté, puis attente d'une période
    entière = image affichée 66 ms), tantôt « deux images dues » (une sautée).

    Désormais :
    - le réveil est calculé depuis l'horloge : on se réveille quand l'image en
      tête de file devient due (``wake_delay``), jamais une période « à
      l'aveugle » ;
    - un réveil un peu trop tôt n'est pas un raté : on se rendort le temps
      restant ;
    - une image n'est sautée que si la SUIVANTE est déjà en retard de plus
      d'un quart d'image (``skip_late_us``) : un retard de minuterie de 15 ms
      ne fait plus perdre d'image ;
    - une attente est découpée en tranches courtes (``max_wait_seconds``) :
      sous Windows, Qt sert les attentes courtes avec une minuterie précise.
    """

    fps_numerator: int
    fps_denominator: int
    early_us: int = 2_000
    max_wait_seconds: float = 0.015
    skip_fraction: float = 0.25
    # Statistiques (diagnostic).
    late_rebases: int = 0  # images présentées avec plus d'1/2 image de retard
    max_lateness_ms: float = 0.0
    lateness_total_ms: float = 0.0
    presented: int = 0
    early_wakeups: int = 0

    def __post_init__(self) -> None:
        self.fps_numerator = max(1, int(self.fps_numerator))
        self.fps_denominator = max(1, int(self.fps_denominator))
        self.early_us = max(0, int(self.early_us))
        self.max_wait_seconds = max(0.001, float(self.max_wait_seconds))
        self.skip_fraction = max(0.0, float(self.skip_fraction))

    @property
    def period_seconds(self) -> float:
        return self.fps_denominator / self.fps_numerator

    @property
    def period_us(self) -> int:
        return round(1_000_000 * self.fps_denominator / self.fps_numerator)

    @property
    def skip_late_us(self) -> int:
        return round(self.period_us * self.skip_fraction)

    def start(self, now: float | None = None) -> None:  # noqa: ARG002 - API
        self.reset()

    def reset(self) -> None:
        self.late_rebases = 0
        self.max_lateness_ms = 0.0
        self.lateness_total_ms = 0.0
        self.presented = 0
        self.early_wakeups = 0

    def is_due(self, frame_position_us: int, clock_position_us: int) -> bool:
        return int(frame_position_us) <= int(clock_position_us) + self.early_us

    def wake_delay(self, frame_position_us: int | None, clock_position_us: int) -> float:
        """Secondes avant que l'image ``frame_position_us`` soit due.

        Sans image en file : courte attente (la file se remplit vite).
        """

        if frame_position_us is None:
            return min(0.004, self.period_seconds / 4.0)
        remaining_us = int(frame_position_us) - self.early_us - int(clock_position_us)
        if remaining_us <= 0:
            return 0.0
        return min(self.max_wait_seconds, remaining_us / 1_000_000.0)

    def frame_presented(self, frame_position_us: int, clock_position_us: int) -> None:
        lateness_ms = max(0, int(clock_position_us) - int(frame_position_us)) / 1_000.0
        self.presented += 1
        self.lateness_total_ms += lateness_ms
        self.max_lateness_ms = max(self.max_lateness_ms, lateness_ms)
        if lateness_ms * 1_000 > self.period_us / 2:
            self.late_rebases += 1

    @property
    def mean_lateness_ms(self) -> float:
        return self.lateness_total_ms / self.presented if self.presented else 0.0
