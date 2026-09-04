"""Catalyst prediction schemas: what the model returns, and what the API serves."""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, Field

from api.schemas.market import Quote

# ---------- model output (strict JSON schema) ----------


class Adjustment(BaseModel):
    factor: str
    points: int
    rationale: str


class ProbabilityDraft(BaseModel):
    reference_class: str
    base_rate_pct: int
    adjustments: list[Adjustment]
    estimate_pct: int
    range_low_pct: int
    range_high_pct: int


class EvidencePoint(BaseModel):
    point: str
    headline_ids: list[str]


class EvidenceDraft(BaseModel):
    supporting: list[EvidencePoint]
    contrary: list[EvidencePoint]


class SignalDraft(BaseModel):
    signal: str
    where_to_check: str
    by_when: str
    prob_if_observed_pct: int


class SignalsDraft(BaseModel):
    confirmation: list[SignalDraft]
    invalidation: list[SignalDraft]


ResolutionType = Literal[
    "scheduled_event",
    "official_announcement",
    "data_print",
    "filing",
    "price_or_index_level",
    "other",
]


class Resolution(BaseModel):
    type: ResolutionType
    source: str
    threshold: str


class PredictionDraft(BaseModel):
    title: str
    claim: str
    resolution: Resolution
    resolution_deadline: str
    thesis: str
    probability: ProbabilityDraft
    evidence: EvidenceDraft
    already_in_headlines: bool
    signals: SignalsDraft
    search_terms: list[str]


class PredictionsDraft(BaseModel):
    predictions: list[PredictionDraft]
    focus_note: str


class CandidateDraft(BaseModel):
    ticker: str
    company_name: str
    direction: Literal["benefits", "harmed"]
    exposure_type: Literal["pure_play", "major_segment", "diversified"]
    segment: str
    mechanism: str
    time_to_impact: Literal["<1q", "1-2q", "2-4q", ">1y"]
    linkage: Literal["direct", "indirect"]


class CandidatesDraft(BaseModel):
    candidates: list[CandidateDraft]


# ---------- served shapes ----------


class SourceRef(BaseModel):
    id: str
    title: str
    source: str = ""
    url: str = ""
    published: str | None = None


class HeadlineOverlap(BaseModel):
    headline_id: str
    title: str
    score: float


class Signal(SignalDraft):
    pass


class Signals(BaseModel):
    confirmation: list[Signal] = Field(default_factory=list)
    invalidation: list[Signal] = Field(default_factory=list)


class Probability(ProbabilityDraft):
    confidence: Literal["low", "medium", "high"] = "medium"


class Company(BaseModel):
    ticker: str
    company_name: str
    exchange: str | None = None
    direction: str
    exposure_type: str
    segment: str
    mechanism: str
    time_to_impact: str
    linkage: str
    quote: Quote | None = None
    replaced_from: str | None = None


class Rejected(BaseModel):
    ticker: str
    company_name: str
    reason: str


class Beneficiaries(BaseModel):
    companies: list[Company] = Field(default_factory=list)
    rejected: list[Rejected] = Field(default_factory=list)
    as_of: str
    model: str = ""
    note: str | None = None


class Prediction(BaseModel):
    id: str
    title: str
    claim: str
    resolution: Resolution
    resolution_deadline: str
    thesis: str
    probability: Probability
    evidence: EvidenceDraft
    already_in_headlines: bool
    headline_overlap: HeadlineOverlap | None = None
    signals: Signals
    search_terms: list[str] = Field(default_factory=list)
    sources: list[SourceRef] = Field(default_factory=list)
    validation_notes: list[str] = Field(default_factory=list)
    beneficiaries: Beneficiaries | None = None


class ContextSummary(BaseModel):
    fetched_at: str
    window_hours: int
    headline_count: int
    source_count: int
    feeds_ok: int
    feeds_total: int
    theme_count: int
    headlines_in_prompt: int
    failed_feeds: list[str] = Field(default_factory=list)


class CatalystRun(BaseModel):
    id: int
    created_at: str
    focus: str | None = None
    focus_note: str = ""
    model: str = ""
    context: ContextSummary
    predictions: list[Prediction]
    dropped: list[str] = Field(default_factory=list)


class GenerateRequest(BaseModel):
    focus: str | None = Field(default=None, max_length=200)
