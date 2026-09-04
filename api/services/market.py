"""yfinance wrapper: batched quotes, profile, and history with TTL caches and a circuit breaker; never raises."""

import asyncio
import logging
import math
import threading
import time
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Generic, TypeVar

from api.schemas.market import History, Profile, Quote
from api.services.tickers import normalize_symbol

logger = logging.getLogger(__name__)

PROJECT_ROOT = Path(__file__).resolve().parents[2]
YF_CACHE_DIR = PROJECT_ROOT / "data" / "yf_cache"
QUOTE_TTL_S = 600
PROFILE_TTL_S = 86400
HISTORY_TTL_S = 3600
NEGATIVE_TTL_S = 300  # failures are remembered so repeated page loads do not hammer Yahoo
MAX_WORKERS = 6
MAX_CONCURRENT_FETCHES = 2
BREAKER_FAILURES = 3
BREAKER_COOLDOWN_S = 600
YF_US_EXCHANGES: frozenset[str] = frozenset({"NMS", "NGM", "NCM", "NYQ", "ASE", "BATS"})

T = TypeVar("T")
Outcome = tuple[Any, str | None]


def _monotonic() -> float:
    """Monotonic clock used for cache expiry and the breaker (indirection so tests can advance time)."""
    return time.monotonic()


class _TTLCache(Generic[T]):
    """Thread-safe dict of key -> (expires_at, value); None values get the shorter negative TTL."""

    def __init__(self, ttl_s: float) -> None:
        self.ttl_s = ttl_s
        self._items: dict[str, tuple[float, T | None]] = {}
        self._lock = threading.Lock()

    def get(self, key: str, allow_stale: bool = False) -> tuple[bool, T | None]:
        """Return (hit, value); with allow_stale an expired entry still counts as a hit."""
        with self._lock:
            entry = self._items.get(key)
        if entry is None or (not allow_stale and entry[0] <= _monotonic()):
            return False, None
        return True, entry[1]

    def set(self, key: str, value: T | None) -> None:
        """Store a value with the full TTL, or a None with the negative TTL."""
        ttl = self.ttl_s if value is not None else NEGATIVE_TTL_S
        with self._lock:
            self._items[key] = (_monotonic() + ttl, value)

    def size(self) -> int:
        """Number of stored entries (expired ones included until overwritten)."""
        with self._lock:
            return len(self._items)

    def clear(self) -> None:
        """Drop every entry."""
        with self._lock:
            self._items.clear()


class _Provider:
    """Circuit-breaker state for Yahoo: opens for BREAKER_COOLDOWN_S after BREAKER_FAILURES consecutive failures."""

    def __init__(self) -> None:
        self.failures = 0
        self.degraded_until: float | None = None
        self.degraded_until_wall: datetime | None = None
        self.last_error: str | None = None
        self._lock = threading.Lock()

    def is_degraded(self) -> bool:
        """True while the cooldown window is open (network calls are skipped)."""
        with self._lock:
            return self._open()

    def record_success(self) -> None:
        """Any successful fetch closes the breaker and resets the failure count."""
        with self._lock:
            self.failures = 0
            self.degraded_until = None
            self.degraded_until_wall = None

    def record_failure(self, error: str) -> None:
        """Count a failure; at the threshold open the breaker (a further failure after cooldown re-opens it)."""
        with self._lock:
            self.failures += 1
            self.last_error = error
            if self.failures >= BREAKER_FAILURES:
                self.degraded_until = _monotonic() + BREAKER_COOLDOWN_S
                self.degraded_until_wall = datetime.now(timezone.utc) + timedelta(seconds=BREAKER_COOLDOWN_S)
                logger.error("market data degraded for %ss after %d failures: %s", BREAKER_COOLDOWN_S, self.failures, error)

    def degraded_until_iso(self) -> str | None:
        """ISO timestamp of the cooldown end, or None when not degraded."""
        with self._lock:
            if not self._open() or self.degraded_until_wall is None:
                return None
            return self.degraded_until_wall.isoformat(timespec="seconds")

    def _open(self) -> bool:
        return self.degraded_until is not None and _monotonic() < self.degraded_until


_quotes: _TTLCache[Quote] = _TTLCache(QUOTE_TTL_S)
_profiles: _TTLCache[Profile] = _TTLCache(PROFILE_TTL_S)
_histories: _TTLCache[History] = _TTLCache(HISTORY_TTL_S)
_provider = _Provider()
_fetch_slots = threading.BoundedSemaphore(MAX_CONCURRENT_FETCHES)
_yf_configured = False
_cold_start = True  # no quote fetched yet in this process (see _quote_outcomes)


def clear_caches() -> None:
    """Empty the quote, profile, and history caches."""
    _quotes.clear()
    _profiles.clear()
    _histories.clear()


def reset_provider() -> None:
    """Close the circuit breaker, forget the last error, and restore cold-start state (tests)."""
    global _provider, _cold_start
    _provider = _Provider()
    _cold_start = True


def status() -> dict[str, Any]:
    """Provider health for /health: {ok, degraded_until, last_error, cache_size}."""
    return {
        "ok": not _provider.is_degraded(),
        "degraded_until": _provider.degraded_until_iso(),
        "last_error": _provider.last_error,
        "cache_size": _quotes.size() + _profiles.size() + _histories.size(),
    }


def is_us_exchange_code(code: str | None) -> bool:
    """True when a yfinance exchange code denotes a US listing (Nasdaq, NYSE, NYSE American, BATS)."""
    return (code or "").strip().upper() in YF_US_EXCHANGES


def get_quotes(symbols: list[str]) -> dict[str, Quote | None]:
    """Fetch delayed quotes for a batch (keys normalized); failures map to None; stale cache when degraded."""
    return _resolve(_quotes, _unique_symbols(symbols), lambda s: s, _fetch_quotes)


def get_profile(symbol: str) -> Profile | None:
    """Fetch the (slow) company profile via .info, cached for a day; None on any failure."""
    key = normalize_symbol(symbol)
    if not key:
        return None
    return _resolve(_profiles, [key], lambda s: s, _fetch_profiles).get(key)


def get_history(symbol: str, period: str = "6mo") -> History | None:
    """Daily-close history for one symbol (see get_history_batch); None on any failure."""
    key = normalize_symbol(symbol)
    if not key:
        return None
    return get_history_batch([key], period).get(key)


def get_history_batch(symbols: list[str], period: str = "6mo") -> dict[str, History | None]:
    """Download several symbols' daily closes in one call (e.g. a ticker plus SPY); per-symbol None on failure."""
    wanted = _unique_symbols(symbols)
    return _resolve(_histories, wanted, lambda s: f"{s}:{period}", lambda missing: _fetch_histories(missing, period))


async def aget_quotes(symbols: list[str]) -> dict[str, Quote | None]:
    """Async wrapper for get_quotes."""
    return await asyncio.to_thread(get_quotes, list(symbols))


async def aget_profile(symbol: str) -> Profile | None:
    """Async wrapper for get_profile."""
    return await asyncio.to_thread(get_profile, symbol)


async def aget_history(symbol: str, period: str = "6mo") -> History | None:
    """Async wrapper for get_history."""
    return await asyncio.to_thread(get_history, symbol, period)


async def aget_history_batch(symbols: list[str], period: str = "6mo") -> dict[str, History | None]:
    """Async wrapper for get_history_batch."""
    return await asyncio.to_thread(get_history_batch, list(symbols), period)


def _yf() -> Any:
    """Import yfinance lazily (so importing this module never touches the network) and configure it once."""
    global _yf_configured
    import yfinance

    if not _yf_configured:
        _yf_configured = True
        _configure_yf(yfinance)
    return yfinance


def _configure_yf(yfinance: Any) -> None:
    """Point yfinance's cache at data/yf_cache and create its SQLite stores before any pool thread runs."""
    try:
        YF_CACHE_DIR.mkdir(parents=True, exist_ok=True)
        yfinance.set_tz_cache_location(str(YF_CACHE_DIR))
        cache = getattr(yfinance, "cache", None)
        for warm_up in ("get_tz_cache", "get_cookie_cache"):  # initialise on one thread; avoids a first-run race
            if callable(getattr(cache, warm_up, None)):
                getattr(cache, warm_up)()
    except Exception as exc:  # noqa: BLE001
        logger.warning("could not configure yfinance cache at %s: %s", YF_CACHE_DIR, exc)


def _resolve(
    cache: _TTLCache[Any],
    wanted: list[str],
    key_of: Callable[[str], str],
    fetch: Callable[[list[str]], dict[str, Any]],
) -> dict[str, Any]:
    """Serve from cache; fetch the rest unless the breaker is open, in which case serve stale values or None."""
    results: dict[str, Any] = {}
    missing: list[str] = []
    for symbol in wanted:
        hit, cached = cache.get(key_of(symbol))
        if hit:
            results[symbol] = cached
        else:
            missing.append(symbol)
    if missing and not _provider.is_degraded():
        fetched = fetch(missing)
        for symbol, value in fetched.items():
            cache.set(key_of(symbol), value)
        results.update(fetched)
    elif missing:
        results.update({symbol: cache.get(key_of(symbol), allow_stale=True)[1] for symbol in missing})
    return {symbol: results.get(symbol) for symbol in wanted}


def _attempt(fn: Callable[..., Any], *args: Any) -> Outcome:
    """Call fn and return (result, None), or (None, error message) if it raised; never raises."""
    try:
        return fn(*args), None
    except Exception as exc:  # noqa: BLE001 - market data must never raise into the request path
        logger.warning("%s%s failed: %s", fn.__name__, args, exc)
        return None, f"{fn.__name__}: {exc}"


def _record_batch(results: dict[str, Any], errors: list[str | None]) -> None:
    """Breaker accounting: any value is a success; otherwise an exception, or 2+ symbols with no data, is a failure."""
    problems = [e for e in errors if e]
    if any(value is not None for value in results.values()):
        _provider.record_success()
    elif problems:
        _provider.record_failure(problems[0])
    elif len(results) >= 2:
        _provider.record_failure("no data returned for any symbol in batch")


def _unique_symbols(symbols: list[str]) -> list[str]:
    """Normalize symbols, dropping blanks and duplicates while preserving order."""
    out: list[str] = []
    for raw in symbols:
        key = normalize_symbol(raw)
        if key and key not in out:
            out.append(key)
    return out


def _fetch_quotes(symbols: list[str]) -> dict[str, Quote | None]:
    """Fetch quotes for uncached symbols through a thread pool, under the concurrency limit."""
    with _fetch_slots:
        tickers, batch_error = _attempt(_batch_tickers, symbols)
        tickers = tickers or {}
        outcomes = _quote_outcomes(symbols, tickers)
        for symbol in [s for s, (value, error) in outcomes.items() if value is None and error]:
            outcomes[symbol] = _attempt(_build_quote, symbol, tickers.get(symbol))  # one sequential retry
        for symbol in [s for s, (value, _) in outcomes.items() if value is None]:
            outcomes[symbol] = _history_fallback(symbol, tickers.get(symbol), outcomes[symbol])
    results = {s: value for s, (value, _) in outcomes.items()}
    _record_batch(results, [batch_error, *(error for _, error in outcomes.values())])
    return results


def _quote_outcomes(symbols: list[str], tickers: dict[str, Any]) -> dict[str, Outcome]:
    """Per-symbol lookups in a pool; on a cold process the first runs alone so yfinance's caches initialise on one thread."""
    global _cold_start
    outcomes: dict[str, Outcome] = {}
    if _cold_start:  # yfinance's SQLite tz/cookie caches and crumb fetch are not thread-safe until warmed
        _cold_start = False
        outcomes[symbols[0]] = _attempt(_build_quote, symbols[0], tickers.get(symbols[0]))
    rest = [s for s in symbols if s not in outcomes]
    with ThreadPoolExecutor(max_workers=MAX_WORKERS) as pool:
        futures = {s: pool.submit(_attempt, _build_quote, s, tickers.get(s)) for s in rest}
        outcomes.update({s: future.result() for s, future in futures.items()})
    return outcomes


def _fetch_profiles(symbols: list[str]) -> dict[str, Profile | None]:
    """Fetch profiles one by one (the .info endpoint has no batch form)."""
    results: dict[str, Profile | None] = {}
    for symbol in symbols:
        with _fetch_slots:
            value, error = _attempt(_fetch_profile, symbol)
        _record_batch({symbol: value}, [error])
        results[symbol] = value
    return results


def _fetch_histories(symbols: list[str], period: str) -> dict[str, History | None]:
    """Download all symbols in one yf.download call and derive a History per symbol."""
    with _fetch_slots:
        frame, batch_error = _attempt(_download_frame, symbols, period)
    outcomes = {s: _attempt(_frame_to_history, frame, s, len(symbols) == 1) for s in symbols}
    results = {s: value for s, (value, _) in outcomes.items()}
    _record_batch(results, [batch_error, *(error for _, error in outcomes.values())])
    return results


def _batch_tickers(symbols: list[str]) -> dict[str, Any]:
    """Create yfinance Ticker objects for a batch, keyed by upper-case symbol."""
    tickers = _yf().Tickers(" ".join(symbols)).tickers
    return {str(key).upper(): ticker for key, ticker in tickers.items()}


def _build_quote(symbol: str, ticker: Any) -> Quote | None:
    """Read fast_info from a Ticker (created on demand) into a Quote; None if there is no price."""
    if ticker is None:
        ticker = _yf().Ticker(symbol)
    fast_info = ticker.fast_info
    price = _opt_num(fast_info.last_price)  # errors propagate: a cold-start yfinance raises here and we retry
    if price is None:
        return None
    previous_close = _fi_num(fast_info, "previous_close")
    year_low = _fi_num(fast_info, "year_low")
    year_high = _fi_num(fast_info, "year_high")
    return Quote(
        symbol=symbol,
        price=price,
        previous_close=previous_close,
        change_pct=_pct_change(price, previous_close),
        currency=_fi_str(fast_info, "currency"),
        market_cap=_fi_num(fast_info, "market_cap"),
        exchange=_fi_str(fast_info, "exchange"),
        year_low=year_low,
        year_high=year_high,
        pct_of_52w_range=_pct_of_range(price, year_low, year_high),
        as_of=_now_iso(),
    )


def _history_fallback(symbol: str, ticker: Any, previous: Outcome) -> Outcome:
    """fast_info gave nothing (some ADRs, e.g. SHEL): try a reduced Quote from recent closes, else keep the outcome."""
    value, error = _attempt(_quote_from_history, symbol, ticker)
    return (value, None) if value is not None else (None, previous[1] or error)


def _quote_from_history(symbol: str, ticker: Any) -> Quote | None:
    """Price/previous_close/change from the last two daily closes (source 'yahoo-history'); None if no data."""
    if ticker is None:
        ticker = _yf().Ticker(symbol)
    closes = [close for _, close in _series_points(ticker.history(period="5d"), "Close", symbol, True)]
    if not closes:
        return None
    price = closes[-1]
    previous_close = closes[-2] if len(closes) > 1 else None
    return Quote(
        symbol=symbol,
        price=price,
        previous_close=previous_close,
        change_pct=_pct_change(price, previous_close),
        as_of=_now_iso(),
        source="yahoo-history",
    )


def _fetch_profile(symbol: str) -> Profile | None:
    """Read .info into a Profile; None when Yahoo returns no name (unknown symbol)."""
    info = _yf().Ticker(symbol).info or {}
    name = info.get("shortName") or info.get("longName")
    if not name:
        return None
    return Profile(
        symbol=symbol,
        name=str(name),
        sector=_opt_str(info.get("sector")),
        industry=_opt_str(info.get("industry")),
        market_cap=_opt_num(info.get("marketCap")),
        avg_volume=_opt_num(info.get("averageVolume")),
    )


def _download_frame(symbols: list[str], period: str) -> Any:
    """Run yf.download for the batch (daily, auto-adjusted, silent; threads=False avoids yfinance's cold-start race)."""
    return _yf().download(
        " ".join(symbols), period=period, interval="1d", auto_adjust=True, progress=False, threads=False
    )


def _frame_to_history(frame: Any, symbol: str, single: bool) -> History | None:
    """Derive returns, drawdown, and volume ratio for one symbol from a download frame; None when no closes."""
    closes = _series_points(frame, "Close", symbol, single)
    if not closes:
        return None
    volumes = [volume for _, volume in _series_points(frame, "Volume", symbol, single)]
    values = [close for _, close in closes]
    last = values[-1]
    history = History(
        symbol=symbol,
        ret_1w=_trailing_return(values, 5),
        ret_1m=_trailing_return(values, 21),
        ret_3m=_trailing_return(values, 63),
        ret_6m=_pct_change(last, values[0]) if len(values) > 1 else None,
        drawdown_from_high_pct=_pct_change(last, max(values)),
        volume_ratio_10d_vs_6m=_volume_ratio(volumes),
        as_of=_now_iso(),
    )
    return history.attach_closes(closes)


def _series_points(frame: Any, column: str, symbol: str, single: bool) -> list[tuple[str, float]]:
    """(ISO date, value) pairs for one column/symbol from a flat or MultiIndex download frame."""
    if frame is None or getattr(frame, "empty", True) or column not in frame:
        return []
    series = frame[column]
    if hasattr(series, "columns"):  # MultiIndex columns -> one sub-column per symbol
        if symbol in series.columns:
            series = series[symbol]
        elif single and len(series.columns) == 1:
            series = series.iloc[:, 0]
        else:
            return []
    out: list[tuple[str, float]] = []
    for stamp, value in series.dropna().items():
        number = _opt_num(value)
        if number is not None:
            out.append((_date_str(stamp), number))
    return out


def _volume_ratio(volumes: list[float], recent: int = 10) -> float | None:
    """Mean volume of the last `recent` sessions over the mean of the whole period; None if too short."""
    if len(volumes) <= recent:
        return None
    period_mean = sum(volumes) / len(volumes)
    if period_mean <= 0:
        return None
    return (sum(volumes[-recent:]) / recent) / period_mean


def _trailing_return(values: list[float], offset: int) -> float | None:
    """Percent change from `offset` trading days ago, or None if the window is too short."""
    if len(values) <= offset:
        return None
    return _pct_change(values[-1], values[-1 - offset])


def _pct_change(current: float | None, base: float | None) -> float | None:
    """(current / base - 1) * 100, or None when either side is missing or base is zero."""
    if current is None or base is None or base == 0:
        return None
    return (current / base - 1.0) * 100.0


def _pct_of_range(price: float, low: float | None, high: float | None) -> float | None:
    """Position of price inside [low, high] as 0-100 (clamped), or None if the range is unusable."""
    if low is None or high is None or high <= low:
        return None
    return min(100.0, max(0.0, (price - low) / (high - low) * 100.0))


def _fi_num(fast_info: Any, key: str) -> float | None:
    """Numeric fast_info attribute, or None (yfinance may raise or return NaN for missing data)."""
    try:
        return _opt_num(getattr(fast_info, key))
    except Exception:  # noqa: BLE001 - fast_info properties raise for unknown symbols
        return None


def _fi_str(fast_info: Any, key: str) -> str | None:
    """String fast_info attribute, or None if missing or raising."""
    try:
        return _opt_str(getattr(fast_info, key))
    except Exception:  # noqa: BLE001
        return None


def _opt_num(value: Any) -> float | None:
    """Coerce to a finite float, else None."""
    if value is None or isinstance(value, bool):
        return None
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return number if math.isfinite(number) else None


def _opt_str(value: Any) -> str | None:
    """Coerce to a non-empty string, else None."""
    text = str(value).strip() if value is not None else ""
    return text or None


def _date_str(stamp: Any) -> str:
    """ISO date (YYYY-MM-DD) from a pandas Timestamp or datetime-like index value."""
    if hasattr(stamp, "date"):
        return stamp.date().isoformat()
    return str(stamp)[:10]


def _now_iso() -> str:
    """Current UTC time as an ISO-8601 string with second precision."""
    return datetime.now(timezone.utc).isoformat(timespec="seconds")
