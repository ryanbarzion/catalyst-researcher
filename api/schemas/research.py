"""Research report schemas."""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, Field

from api.schemas.catalysts import Signals, SignalsDraft


class MarketSnapshot(BaseModel):
    symbol: str
    name: str = ""
    sector: str | None = None
    industry: str | None = None
    price: float | None = None
    change_pct: float | None = None
    market_cap: float | None = None
    currency: str | None = None
    pct_of_52w_range: float | None = None
    ret_1w: float | None = None
    ret_1m: float | None = None
    ret_3m: float | None = None
    ret_6m: float | None = None
    spy_ret_1m: float | None = None
    spy_ret_3m: float | None = None
    rel_1m_vs_spy: float | None = None
    rel_3m_vs_spy: float | None = None
    first_seen_date: str | None = None
    ret_since_first_seen: float | None = None
    rel_since_first_seen_vs_spy: float | None = None
    volume_ratio_10d_vs_6m: float | None = None
    as_of: str | None = None
    quote_available: bool = False


class NewsWeek(BaseModel):
    week_start: str
    count: int
    catalyst_mentions: int


class NewsVolume(BaseModel):
    weeks: list[NewsWeek] = Field(default_factory=list)
    total: int = 0
    catalyst_mentions: int = 0
    share_mentioning_catalyst: float = 0.0


class EvidenceItem(BaseModel):
    id: str
    title: str
    source: str = ""
    published: str | None = None
    url: str = ""
    query: str = ""


# ---------- model output ----------


class CatalystLink(BaseModel):
    segment: str
    mechanism: str
    materiality: Literal["low", "medium", "high"]
    rationale: str


class Step(BaseModel):
    step: str
    status: Literal["done", "pending", "unknown"]
    evidence_ids: list[str]


class CatalystProbabilityReview(BaseModel):
    carried_pct: int
    revised_pct: int
    revision_reason: str


class CompanyCapture(BaseModel):
    probability_pct: int
    rationale: str


class PricedIn(BaseModel):
    verdict: Literal["low", "partial", "high"]
    rationale: str
    evidence_ids: list[str]
    disagrees_with_prior_because: str


class KeyDate(BaseModel):
    date: str
    event: str
    why_it_matters: str


class Risk(BaseModel):
    risk: str
    severity: Literal["low", "medium", "high"]
    mitigant: str


class ResearchDraft(BaseModel):
    summary: str
    catalyst_link: CatalystLink
    what_must_happen: list[Step]
    catalyst_probability: CatalystProbabilityReview
    company_capture: CompanyCapture
    priced_in: PricedIn
    key_dates: list[KeyDate]
    signals: SignalsDraft
    risks: list[Risk]


# ---------- served ----------


class ResearchReport(BaseModel):
    watchlist_id: int
    ticker: str
    company_name: str
    catalyst_title: str
    generated_at: str
    model: str = ""
    summary: str
    catalyst_link: CatalystLink
    what_must_happen: list[Step]
    catalyst_probability: CatalystProbabilityReview
    company_capture: CompanyCapture
    joint_probability_pct: int
    priced_in: PricedIn
    priced_in_prior: str
    key_dates: list[KeyDate]
    signals: Signals
    risks: list[Risk]
    snapshot: MarketSnapshot
    news_volume: NewsVolume
    sources: list[EvidenceItem]
    notes: list[str] = Field(default_factory=list)
