"""Database tables: watchlist items and catalyst runs."""

from __future__ import annotations

from datetime import datetime, timezone

from sqlmodel import Field, SQLModel


def utcnow() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None)


STATUSES = ("watching", "confirmed", "invalidated", "archived")


class WatchlistItem(SQLModel, table=True):
    __tablename__ = "watchlist_item"

    id: int | None = Field(default=None, primary_key=True)
    created_at: datetime = Field(default_factory=utcnow)
    updated_at: datetime = Field(default_factory=utcnow)
    status: str = Field(default="watching", index=True)
    owner_id: str = Field(default="public", index=True)  # anonymous per-browser id from the X-Owner header

    ticker: str = Field(index=True)
    company_name: str = ""
    catalyst_title: str = Field(index=True)
    probability_pct: int | None = None
    resolution_deadline: str | None = None
    notes: str = ""

    snapshot_json: str = "{}"  # {"prediction": Prediction (without beneficiaries), "company": Company}
    research_json: str | None = None
    research_at: datetime | None = None

    last_price: float | None = None
    last_change_pct: float | None = None
    last_quote_at: str | None = None


class CatalystRunRow(SQLModel, table=True):
    __tablename__ = "catalyst_run"

    id: int | None = Field(default=None, primary_key=True)
    created_at: datetime = Field(default_factory=utcnow)
    focus: str | None = None
    model: str = ""
    payload_json: str = "{}"  # CatalystRun as JSON (predictions include beneficiaries once found)
