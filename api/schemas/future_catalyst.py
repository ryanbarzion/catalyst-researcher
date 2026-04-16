"""Schemas for Future Catalysts Probability feature."""

from pydantic import BaseModel, Field


class FutureCatalystPrediction(BaseModel):
    catalyst_title: str
    catalyst_description: str  # Why it could happen
    probability_pct: int = Field(ge=1, le=99)  # 1-99
    probability_reasoning: str  # Why that probability
    time_horizon: str  # e.g. "6-12 months"
    confirmation_signals: list[str] = Field(default_factory=list)
    invalidation_signals: list[str] = Field(default_factory=list)


class FutureCatalystsResponse(BaseModel):
    predictions: list[FutureCatalystPrediction]
    world_context_summary: str


class StocksForCatalystRequest(BaseModel):
    catalyst_title: str
    catalyst_description: str
    probability_reasoning: str


class StockCandidate(BaseModel):
    symbol: str
    rationale: str
    exposure: str


class StocksForCatalystResponse(BaseModel):
    stocks: list[StockCandidate]
