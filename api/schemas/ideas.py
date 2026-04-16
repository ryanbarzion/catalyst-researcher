from datetime import datetime
from pydantic import BaseModel, Field


class IdeaCreate(BaseModel):
    status: str = "Monitoring"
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
    catalyst_prob: int = Field(ge=1, le=10)
    mispricing: int = Field(ge=1, le=10)
    quality: int = Field(ge=1, le=10)
    valuation: int = Field(ge=1, le=10)
    total: int = Field(ge=1, le=10)
    priced_in_score: int | None = Field(default=None, ge=1, le=10)
    news_saturation_count: int | None = Field(default=None, ge=0)
    crowding_reasoning: str | None = None
    strategy_fit_score: int | None = Field(default=None, ge=1, le=10)
    source_quality_score: int | None = Field(default=None, ge=1, le=10)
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


class IdeaManualCreate(BaseModel):
    ticker: str
    catalyst_theme: str
    hypothesis: str
    status: str = "Monitoring"
    company: str | None = None
    catalyst_summary: str | None = None
    catalyst_window: str | None = None
    catalyst_window_start_date: str | None = None
    catalyst_window_end_date: str | None = None
    catalyst_status: str | None = None
    tags: str | None = None


class IdeaResponse(BaseModel):
    id: int
    created_at: datetime
    status: str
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
    sources: str
    catalyst_prob: int
    mispricing: int
    quality: int
    valuation: int
    total: int
    priced_in_score: int | None
    news_saturation_count: int | None
    crowding_reasoning: str | None
    strategy_fit_score: int | None
    source_quality_score: int | None
    notes: str | None
    hypothesis: str | None
    thesis_last_updated_at: datetime | None
    catalyst_window_start_date: str | None
    catalyst_window_end_date: str | None
    catalyst_status: str | None
    tags: str | None
    next_milestones: str | None
    confirmation_signals: str | None
    invalidation_signals: str | None
    end_of_line_risk: bool | None
    end_of_line_reason: str | None
    report_md: str | None

    class Config:
        from_attributes = True


class IdeaPatch(BaseModel):
    status: str | None = None
    report_md: str | None = None
    catalyst_theme: str | None = None
    catalyst_summary: str | None = None
    catalyst_window: str | None = None
    why_benefits: str | None = None
    valuation_notes: str | None = None
    mispricing_notes: str | None = None
    risks_invalidation: str | None = None
    priced_in_score: int | None = Field(default=None, ge=1, le=10)
    news_saturation_count: int | None = Field(default=None, ge=0)
    crowding_reasoning: str | None = None
    strategy_fit_score: int | None = Field(default=None, ge=1, le=10)
    source_quality_score: int | None = Field(default=None, ge=1, le=10)
    notes: str | None = None
    hypothesis: str | None = None
    thesis_last_updated_at: datetime | None = None
    ticker: str | None = None
    company: str | None = None
    industry: str | None = None
    catalyst_prob: int | None = Field(default=None, ge=1, le=10)
    mispricing: int | None = Field(default=None, ge=1, le=10)
    quality: int | None = Field(default=None, ge=1, le=10)
    valuation: int | None = Field(default=None, ge=1, le=10)
    total: int | None = Field(default=None, ge=1, le=10)
    catalyst_window_start_date: str | None = None
    catalyst_window_end_date: str | None = None
    catalyst_status: str | None = None
    tags: str | None = None
    next_milestones: str | None = None
    confirmation_signals: str | None = None
    invalidation_signals: str | None = None
    end_of_line_risk: bool | None = None
    end_of_line_reason: str | None = None


class BulkArchiveRequest(BaseModel):
    ids: list[int] = Field(default_factory=list)


class ArchiveResponse(BaseModel):
    ok: bool
    id: int
    status: str
