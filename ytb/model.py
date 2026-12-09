"""Core data model for the YouTube Title Browser."""

from dataclasses import dataclass, field, asdict


@dataclass
class VideoItem:
    """A single browsable entry (video, search query, subscription...)."""

    title: str
    url: str = ""
    channel: str = ""
    date: str = ""          # ISO date (YYYY-MM-DD) when known, else ""
    snippet: str = ""       # description / extra context
    thumbnail: str = ""     # thumbnail URL when available
    source: str = ""        # which loader produced this item
    extra: dict = field(default_factory=dict)

    def to_dict(self) -> dict:
        d = asdict(self)
        if not d["extra"]:
            d.pop("extra")
        return d