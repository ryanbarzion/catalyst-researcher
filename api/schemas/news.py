"""Pydantic models for world context: headlines, themes, per-feed diagnostics, and the bundle."""

from pydantic import BaseModel, Field


class Headline(BaseModel):
    """One normalized news item. ``id`` is the stable citation key ("H12", "G3")."""

    id: str
    title: str
    source: str
    published: str | None = None  # ISO 8601 UTC, e.g. "2026-09-03T14:02:11Z"; None if undated
    url: str


class Theme(BaseModel):
    """A cluster of related headlines. ``title`` is the most central member headline."""

    id: str
    title: str
    headline_count: int
    domains: list[str] = Field(default_factory=list)
    headline_ids: list[str] = Field(default_factory=list)


class SourceCount(BaseModel):
    name: str
    count: int


class FeedResult(BaseModel):
    """Per-feed fetch diagnostics."""

    name: str
    url: str
    ok: bool
    status: int | None = None  # HTTP status when a response was received
    entries: int = 0  # entries present in the feed document
    kept: int = 0  # entries kept after the window / undated / title-link filters
    error: str | None = None
    ms: int = 0


class WorldContext(BaseModel):
    fetched_at: str  # ISO 8601 UTC
    window_hours: int
    headline_count: int
    source_count: int
    sources: list[SourceCount] = Field(default_factory=list)
    themes: list[Theme] = Field(default_factory=list)
    headlines: list[Headline] = Field(default_factory=list)
    feeds: list[FeedResult] = Field(default_factory=list)
    feeds_ok: int = 0
    feeds_total: int = 0
    feed_errors: list[str] = Field(default_factory=list)  # "<feed name>: <error>", derived from feeds
