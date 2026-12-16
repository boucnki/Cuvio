from __future__ import annotations

from typing import Protocol

from cuvio.core.models import Project


class PlaybackEngine(Protocol):
    """Stable contract allowing the preview backend to be replaced later."""

    def set_project(self, project: Project) -> None: ...

    def play(self) -> None: ...

    def pause(self) -> None: ...

    def toggle(self) -> None: ...

    def seek_timeline(self, position_us: int) -> None: ...

    def stop(self) -> None: ...
