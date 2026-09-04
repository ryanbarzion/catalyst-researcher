"""Watchlist request/response models."""

from __future__ import annotations

import json
from datetime import datetime, timezone
from typing import Any

from pydantic import BaseModel, Field, field_validator

from api.models.watchlist import STATUSES, WatchlistItem
from api.schemas.market import Quote


class WatchlistCreate(BaseModel):
    ticker: str
    company_name: str = ""
    catalyst_title: str
    probability_pct: int | None = Field(default=None, ge=1, le=99)
    resolution_deadline: str | None = None
    snapshot: dict[str, Any] = Field(default_factory=dict)
    price_at_add: float | None = None

    @field_validator("ticker")
    @classmethod
    def _ticker(cls, value: str) -> str:
        cleaned = value.strip().upper().lstrip("$").replace(".", "-")
        if not cleaned:
            raise ValueError("ticker is required")
        return cleaned


class WatchlistUpdate(BaseModel):
    status: str | None = None
    notes: str | None = None
    probability_pct: int | None = Field(default=None, ge=1, le=99)

    @field_validator("status")
    @classmethod
    def _status(cls, value: str | None) -> str | None:
        if value is None:
            return None
        if value not in STATUSES:
            raise ValueError(f"status must be one of {', '.join(STATUSES)}")
        return value


class WatchlistOut(BaseModel):
    id: int
    created_at: datetime
    updated_at: datetime
    status: str
    ticker: str
    company_name: str
    catalyst_title: str
    probability_pct: int | None
    resolution_deadline: str | None
    notes: str
    snapshot: dict[str, Any]
    research: dict[str, Any] | None
    research_at: datetime | None
    quote: Quote | None = None
    last_price: float | None = None
    last_change_pct: float | None = None
    last_quote_at: str | None = None

    @classmethod
    def from_row(cls, row: WatchlistItem, quote: Quote | None = None) -> "WatchlistOut":
        return cls(
            id=row.id or 0,
            created_at=_utc(row.created_at),
            updated_at=_utc(row.updated_at),
            status=row.status,
            ticker=row.ticker,
            company_name=row.company_name,
            catalyst_title=row.catalyst_title,
            probability_pct=row.probability_pct,
            resolution_deadline=row.resolution_deadline,
            notes=row.notes or "",
            snapshot=_obj(row.snapshot_json) or {},
            research=_obj(row.research_json),
            research_at=_utc(row.research_at) if row.research_at else None,
            quote=quote,
            last_price=row.last_price,
            last_change_pct=row.last_change_pct,
            last_quote_at=row.last_quote_at,
        )


class WatchlistExport(BaseModel):
    exported_at: str
    items: list[dict[str, Any]]


def _utc(value: datetime) -> datetime:
    """Rows store naive UTC; tag them so clients convert to local time correctly."""
    return value if value.tzinfo else value.replace(tzinfo=timezone.utc)


def _obj(text: str | None) -> dict[str, Any] | None:
    if not text:
        return None
    try:
        data = json.loads(text)
    except (TypeError, ValueError):
        return None
    return data if isinstance(data, dict) else None
