from pydantic import BaseModel, Field


class ScanRequest(BaseModel):
    rss_feeds_override: list[str] | None = Field(default=None, description="Optional override for RSS feeds")
