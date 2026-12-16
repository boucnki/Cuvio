class CuvioError(Exception):
    """Base error shown to the user."""


class InvalidMediaError(CuvioError):
    """Raised when a file cannot be used as a video asset."""


class TimelineError(CuvioError):
    """Raised when a timeline operation violates its invariants."""


class ProjectFormatError(CuvioError):
    """Raised when a project file is invalid or unsupported."""


class ExportError(CuvioError):
    """Raised when FFmpeg cannot render a project."""


class LutError(CuvioError):
    """Raised when a 3D LUT cannot be imported or used."""


class AnalysisError(CuvioError):
    """Raised when a local media analysis cannot be completed."""


class AnalysisCancelled(Exception):
    """Internal control flow used when the user cancels an analysis."""
