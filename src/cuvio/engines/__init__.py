__all__ = ["ExportEngine", "PlaybackEngine", "TimelineEngine"]


def __getattr__(name: str):
    """Keep engine imports lazy so the data-only transition model stays acyclic."""

    if name == "ExportEngine":
        from .export_engine import ExportEngine
        return ExportEngine
    if name == "PlaybackEngine":
        from .playback_engine import PlaybackEngine
        return PlaybackEngine
    if name == "TimelineEngine":
        from .timeline_engine import TimelineEngine
        return TimelineEngine
    raise AttributeError(name)
