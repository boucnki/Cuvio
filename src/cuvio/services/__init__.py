from __future__ import annotations

from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from .live_preview_service import LivePreviewService
    from .media_library import MediaLibrary
    from .project_manager import ProjectManager

__all__ = ["LivePreviewService", "MediaLibrary", "ProjectManager"]


def __getattr__(name: str) -> Any:
    """Keep the public service API without eager cross-package imports."""
    if name == "LivePreviewService":
        from .live_preview_service import LivePreviewService

        return LivePreviewService
    if name == "MediaLibrary":
        from .media_library import MediaLibrary

        return MediaLibrary
    if name == "ProjectManager":
        from .project_manager import ProjectManager

        return ProjectManager
    raise AttributeError(name)
