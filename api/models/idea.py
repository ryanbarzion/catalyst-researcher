from datetime import datetime
from sqlmodel import Field, SQLModel


class Idea(SQLModel, table=True):
    """Research idea/thesis for catalyst-based options research."""

    id: int | None = Field(default=None, primary_key=True)
    created_at: datetime = Field(default_factory=datetime.utcnow)
    status: str  # Monitoring | Active | Catalyst Hit | Archived
    catalyst_theme: str
    catalyst_summary: str
    catalyst_window: str
    ticker: str
    company: str
    industry: str
    why_benefits: str
    valuation_notes: str
    mispricing_notes: str
    risks_invalidation: str
    sources: str  # JSON array of URLs or "No sources available"
    catalyst_prob: int
    mispricing: int
    quality: int
    valuation: int
    total: int

    priced_in_score: int | None = None
    news_saturation_count: int | None = None
    crowding_reasoning: str | None = None
    strategy_fit_score: int | None = None
    source_quality_score: int | None = None
    notes: str | None = None
    hypothesis: str | None = None
    thesis_last_updated_at: datetime | None = None
    catalyst_window_start_date: str | None = None
    catalyst_window_end_date: str | None = None
    catalyst_status: str | None = None
    tags: str | None = None
    next_milestones: str | None = None
    confirmation_signals: str | None = None
    invalidation_signals: str | None = None
    end_of_line_risk: bool | None = None
    end_of_line_reason: str | None = None

    report_md: str | None = None
