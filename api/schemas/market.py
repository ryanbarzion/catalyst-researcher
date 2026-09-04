"""Pydantic models for ticker validation and market data (quotes, profile, history)."""

from datetime import date

from pydantic import BaseModel, Field, PrivateAttr


class TickerMatch(BaseModel):
    """One row of the SEC ticker directory."""

    ticker: str
    name: str
    exchange: str | None = None
    cik: int | None = None


class Quote(BaseModel):
    """Delayed quote snapshot from Yahoo Finance fast_info."""

    symbol: str
    price: float | None = None
    previous_close: float | None = None
    change_pct: float | None = None
    currency: str | None = None
    market_cap: float | None = None
    exchange: str | None = None
    year_low: float | None = None
    year_high: float | None = None
    pct_of_52w_range: float | None = Field(default=None, ge=0, le=100)
    as_of: str
    delayed: bool = True
    source: str = "yahoo"


class Profile(BaseModel):
    """Slow-path company profile from Yahoo Finance .info."""

    symbol: str
    name: str | None = None
    sector: str | None = None
    industry: str | None = None
    market_cap: float | None = None
    avg_volume: float | None = None


class History(BaseModel):
    """Trailing returns, drawdown from the window high, and 10-session vs period volume ratio."""

    symbol: str
    ret_1w: float | None = None
    ret_1m: float | None = None
    ret_3m: float | None = None
    ret_6m: float | None = None
    drawdown_from_high_pct: float | None = None
    volume_ratio_10d_vs_6m: float | None = None
    as_of: str
    _closes: list[tuple[str, float]] = PrivateAttr(default_factory=list)

    def attach_closes(self, closes: list[tuple[str, float]]) -> "History":
        """Keep the (ISO date, close) series in-process for return_since without serializing it."""
        self._closes = list(closes)
        return self

    def return_since(self, date_iso: str) -> float | None:
        """Close-to-close return (%) from the first session on/after date_iso; None if the date is outside the window."""
        try:
            start = date.fromisoformat(str(date_iso)[:10])
        except ValueError:
            return None
        if not self._closes or start < date.fromisoformat(self._closes[0][0]):
            return None
        base = next((close for day, close in self._closes if date.fromisoformat(day) >= start), None)
        last = self._closes[-1][1]
        if base is None or base == 0:
            return None
        return (last / base - 1.0) * 100.0
