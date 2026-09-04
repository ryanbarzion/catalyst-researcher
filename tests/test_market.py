"""Unit tests for api.services.market with fake yfinance objects, plus one live Yahoo test."""

import asyncio
import math
import threading
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pandas as pd
import pytest

from api.services import market


class FakeFastInfo:
    """Attribute bag mimicking yfinance FastInfo; attributes listed in `raising` raise on access."""

    def __init__(self, raising: set[str] | None = None, **fields: Any) -> None:
        self._fields = fields
        self._raising = raising or set()

    def __getattr__(self, key: str) -> Any:
        if key.startswith("_"):
            raise AttributeError(key)
        if key in self._raising:
            raise KeyError(key)
        return self._fields.get(key)


class FakeTicker:
    """Mimics yfinance.Ticker with configurable fast_info and info (an Exception value raises on access)."""

    def __init__(self, symbol: str, fast_info: Any = None, info: dict[str, Any] | None = None, history: Any = None) -> None:
        self.ticker = symbol
        self._fast_info = fast_info if fast_info is not None else FakeFastInfo()  # default: no data, no error
        self._info = info if info is not None else {}
        self._history = history if history is not None else pd.DataFrame()  # default: no history either
        self.history_calls: list[dict[str, Any]] = []

    @property
    def fast_info(self) -> Any:
        if isinstance(self._fast_info, Exception):
            raise self._fast_info
        return self._fast_info

    def history(self, **kwargs: Any) -> Any:
        self.history_calls.append(kwargs)
        if isinstance(self._history, Exception):
            raise self._history
        return self._history

    @property
    def info(self) -> dict[str, Any]:
        if isinstance(self._info, Exception):
            raise self._info
        return self._info


class FakeYF:
    """Stand-in for the yfinance module: Tickers/Ticker/download backed by dicts and counters."""

    def __init__(self, tickers: dict[str, FakeTicker] | None = None, frame: Any = None) -> None:
        self.registry = tickers or {}
        self.frame = frame
        self.tickers_calls = 0
        self.ticker_calls = 0
        self.download_calls: list[tuple[str, dict[str, Any]]] = []

    def Tickers(self, spaced: str) -> Any:  # noqa: N802 - mirrors the yfinance name
        self.tickers_calls += 1
        symbols = spaced.split()
        return SimpleNamespace(tickers={s: self.registry.get(s, FakeTicker(s)) for s in symbols})

    def Ticker(self, symbol: str) -> FakeTicker:  # noqa: N802
        self.ticker_calls += 1
        return self.registry.get(symbol, FakeTicker(symbol))

    def download(self, symbols: str, **kwargs: Any) -> Any:
        self.download_calls.append((symbols, kwargs))
        if isinstance(self.frame, Exception):
            raise self.frame
        return self.frame


def _raise_tickers(spaced: str) -> Any:
    raise RuntimeError("Tickers is broken")


@pytest.fixture(autouse=True)
def clean_state() -> None:
    market.clear_caches()
    market.reset_provider()
    yield
    market.clear_caches()
    market.reset_provider()


@pytest.fixture
def install(monkeypatch: pytest.MonkeyPatch):
    """Return a function that installs a FakeYF as the lazily imported yfinance module."""

    def _install(fake: FakeYF) -> FakeYF:
        monkeypatch.setattr(market, "_yf", lambda: fake)
        return fake

    return _install


@pytest.fixture
def clock(monkeypatch: pytest.MonkeyPatch) -> dict[str, float]:
    """Controllable monotonic clock for cache TTLs and the breaker."""
    state = {"t": 1000.0}
    monkeypatch.setattr(market, "_monotonic", lambda: state["t"])
    return state


def _aapl_ticker() -> FakeTicker:
    return FakeTicker(
        "AAPL",
        FakeFastInfo(
            last_price=200.0,
            previous_close=190.0,
            currency="USD",
            market_cap=3.0e12,
            exchange="NMS",
            year_low=100.0,
            year_high=300.0,
        ),
    )


def _frame(values: list[float], symbol: str | None = None, volumes: list[float] | None = None) -> pd.DataFrame:
    volumes = volumes if volumes is not None else [1.0] * len(values)
    index = pd.bdate_range("2026-01-01", periods=len(values))
    if symbol is None:
        return pd.DataFrame({"Close": values, "Volume": volumes}, index=index)
    return _multi_frame({symbol: (values, volumes)})


def _multi_frame(data: dict[str, tuple[list[float], list[float]]]) -> pd.DataFrame:
    length = len(next(iter(data.values()))[0])
    index = pd.bdate_range("2026-01-01", periods=length)
    columns = {}
    for symbol, (closes, volumes) in data.items():
        columns[("Close", symbol)] = closes
        columns[("Volume", symbol)] = volumes
    frame = pd.DataFrame(columns, index=index)
    frame.columns = pd.MultiIndex.from_tuples(frame.columns, names=["Price", "Ticker"])
    return frame


def test_get_quotes_computes_fields(install) -> None:
    install(FakeYF({"AAPL": _aapl_ticker()}))
    quote = market.get_quotes(["aapl"])["AAPL"]
    assert quote is not None
    assert quote.price == 200.0 and quote.previous_close == 190.0
    assert quote.change_pct == pytest.approx(200 / 190 * 100 - 100)
    assert quote.pct_of_52w_range == pytest.approx(50.0)
    assert (quote.currency, quote.exchange, quote.market_cap) == ("USD", "NMS", 3.0e12)
    assert quote.delayed is True and quote.source == "yahoo"
    assert quote.as_of.endswith("+00:00")
    assert market.status() == {"ok": True, "degraded_until": None, "last_error": None, "cache_size": 1}


def test_get_quotes_exception_and_missing_price_to_none(install) -> None:
    fake = install(
        FakeYF(
            {
                "AAPL": _aapl_ticker(),
                "BOOM": FakeTicker("BOOM", RuntimeError("yahoo exploded")),
                "NOPE": FakeTicker("NOPE", FakeFastInfo(raising={"last_price"})),
                "NAN": FakeTicker("NAN", FakeFastInfo(last_price=float("nan"))),
            }
        )
    )
    quotes = market.get_quotes(["AAPL", "BOOM", "NOPE", "NAN"])
    assert quotes["AAPL"] is not None
    assert quotes["BOOM"] is None and quotes["NOPE"] is None and quotes["NAN"] is None
    assert fake.tickers_calls == 1 and market.status()["ok"] is True


def test_get_quotes_batch_constructor_failure_falls_back_to_ticker(install, monkeypatch) -> None:
    fake = install(FakeYF({"AAPL": _aapl_ticker()}))
    monkeypatch.setattr(fake, "Tickers", _raise_tickers)
    quotes = market.get_quotes(["AAPL"])
    assert quotes["AAPL"] is not None and fake.ticker_calls == 1


def test_get_quotes_partial_fast_info(install) -> None:
    install(
        FakeYF(
            {
                "X": FakeTicker("X", FakeFastInfo(last_price=10.0, previous_close=float("nan"))),
                "Y": FakeTicker("Y", FakeFastInfo(last_price=10.0, previous_close=0, year_low=10.0, year_high=10.0)),
                "Z": FakeTicker("Z", FakeFastInfo(last_price=500.0, previous_close=5.0, year_low=1.0, year_high=100.0)),
            }
        )
    )
    quotes = market.get_quotes(["X", "Y", "Z"])
    assert quotes["X"].change_pct is None and quotes["X"].pct_of_52w_range is None
    assert quotes["Y"].change_pct is None and quotes["Y"].pct_of_52w_range is None
    assert quotes["Z"].pct_of_52w_range == 100.0  # clamped when price exceeds the 52w high


def test_get_quotes_cache_hit_and_expiry(install, clock) -> None:
    fake = install(FakeYF({"AAPL": _aapl_ticker(), "BAD": FakeTicker("BAD", RuntimeError("x"))}))
    assert market.NEGATIVE_TTL_S == 300
    first = market.get_quotes(["AAPL", "BAD"])
    assert fake.tickers_calls == 1
    second = market.get_quotes(["AAPL", "BAD", " $aapl "])
    assert fake.tickers_calls == 1 and second["AAPL"] is first["AAPL"] and second["BAD"] is None
    clock["t"] += market.NEGATIVE_TTL_S + 1  # the failed symbol is retried, the good one is still cached
    market.get_quotes(["AAPL", "BAD"])
    assert fake.tickers_calls == 2
    clock["t"] += market.QUOTE_TTL_S + 1
    market.get_quotes(["AAPL"])
    assert fake.tickers_calls == 3


def test_get_quotes_empty_and_dedupe(install) -> None:
    fake = install(FakeYF({"AAPL": _aapl_ticker()}))
    assert market.get_quotes([]) == {}
    assert market.get_quotes(["", "  "]) == {}
    assert list(market.get_quotes(["aapl", "AAPL"])) == ["AAPL"]
    assert fake.tickers_calls == 1


def test_breaker_trips_after_three_failed_batches(install, monkeypatch, clock) -> None:
    fake = install(FakeYF())
    monkeypatch.setattr(fake, "Tickers", _raise_tickers)
    for pair in (["A", "B"], ["C", "D"]):
        assert market.get_quotes(pair) == {pair[0]: None, pair[1]: None}
        assert market.status()["ok"] is True
    market.get_quotes(["E", "F"])
    state = market.status()
    assert state["ok"] is False and state["degraded_until"].endswith("+00:00")
    assert "Tickers is broken" in state["last_error"]
    calls = fake.ticker_calls
    assert market.get_quotes(["G"]) == {"G": None} and fake.ticker_calls == calls  # no network while degraded
    clock["t"] += market.BREAKER_COOLDOWN_S + 1
    assert market.status()["ok"] is True and market.status()["degraded_until"] is None
    market.get_quotes(["H"])
    assert fake.ticker_calls > calls  # network resumed


def test_missing_fast_info_price_falls_back_to_history(install) -> None:
    shel = FakeTicker("SHEL", FakeFastInfo(raising={"last_price"}), history=_frame([69.0, 70.0, 72.0]))
    dead = FakeTicker("DEAD", RuntimeError("fast_info broken"), history=RuntimeError("history broken too"))
    empty = FakeTicker("EMPTY", FakeFastInfo(last_price=None), history=pd.DataFrame())
    install(FakeYF({"AAPL": _aapl_ticker(), "SHEL": shel, "DEAD": dead, "EMPTY": empty}))
    quotes = market.get_quotes(["AAPL", "SHEL", "DEAD", "EMPTY"])
    assert quotes["AAPL"].source == "yahoo" and quotes["AAPL"].market_cap == 3.0e12
    fallback = quotes["SHEL"]
    assert fallback is not None and fallback.source == "yahoo-history"
    assert (fallback.price, fallback.previous_close) == (72.0, 70.0)
    assert fallback.change_pct == pytest.approx((72.0 / 70.0 - 1) * 100)
    assert fallback.market_cap is None and fallback.year_low is None and fallback.pct_of_52w_range is None
    assert shel.history_calls == [{"period": "5d"}]
    assert quotes["DEAD"] is None and quotes["EMPTY"] is None
    assert market.status()["ok"] is True


def test_breaker_counts_all_none_batches_but_not_single_none(install) -> None:
    install(FakeYF())  # every symbol -> no price, no exception
    for i in range(5):
        assert market.get_quotes([f"S{i}"]) == {f"S{i}": None}
    assert market.status()["ok"] is True
    for pair in (["A", "B"], ["C", "D"], ["E", "F"]):
        market.get_quotes(pair)
    assert market.status()["ok"] is False
    assert "no data" in market.status()["last_error"]


def test_breaker_resets_on_success_and_counts_profile_errors(install) -> None:
    install(FakeYF({"AAPL": _aapl_ticker(), "ERR": FakeTicker("ERR", info=RuntimeError("info boom"))}))
    market.get_quotes(["A", "B"])
    market.get_quotes(["C", "D"])
    market.get_quotes(["AAPL"])  # success resets the count
    market.get_quotes(["E", "F"])
    market.get_quotes(["G", "H"])
    assert market.status()["ok"] is True
    assert market.get_profile("ERR") is None  # third consecutive failure
    assert market.status()["ok"] is False and "info boom" in market.status()["last_error"]


def test_degraded_serves_stale_cache_without_network(install, monkeypatch, clock) -> None:
    fake = install(FakeYF({"AAPL": _aapl_ticker()}))
    first = market.get_quotes(["AAPL"])["AAPL"]
    assert first is not None
    clock["t"] += 500
    monkeypatch.setattr(fake, "Tickers", _raise_tickers)
    for pair in (["A", "B"], ["C", "D"], ["E", "F"]):
        market.get_quotes(pair)
    assert market.status()["ok"] is False
    clock["t"] += 200  # AAPL's 600s TTL has now elapsed; breaker still open
    calls = (fake.tickers_calls, fake.ticker_calls)
    assert market.get_quotes(["AAPL"])["AAPL"] is first
    assert market.get_quotes(["MSFT"])["MSFT"] is None
    assert (fake.tickers_calls, fake.ticker_calls) == calls


def test_concurrency_limit_is_two() -> None:
    assert market.MAX_CONCURRENT_FETCHES == 2
    assert market._fetch_slots._initial_value == 2


class FlakyTicker(FakeTicker):
    """Raises on the first fast_info access (yfinance cold-start SQLite lock), then behaves normally."""

    def __init__(self, symbol: str, fast_info: Any) -> None:
        super().__init__(symbol, fast_info)
        self.failures_left = 1

    @property
    def fast_info(self) -> Any:
        if self.failures_left:
            self.failures_left -= 1
            raise RuntimeError("database is locked")
        return self._fast_info


def test_transient_error_is_retried_once_sequentially(install) -> None:
    flaky = FlakyTicker("AAPL", _aapl_ticker()._fast_info)
    install(FakeYF({"AAPL": flaky, "DEAD": FakeTicker("DEAD", RuntimeError("always broken"))}))
    quotes = market.get_quotes(["AAPL", "DEAD"])
    assert quotes["AAPL"] is not None and quotes["AAPL"].price == 200.0
    assert quotes["DEAD"] is None
    assert flaky.failures_left == 0 and market.status()["ok"] is True


def test_cold_start_runs_first_symbol_alone_then_uses_pool(install) -> None:
    seen: dict[str, str] = {}

    class RecordingTicker(FakeTicker):
        @property
        def fast_info(self) -> Any:
            seen[self.ticker] = threading.current_thread().name
            return self._fast_info

    install(FakeYF({s: RecordingTicker(s, _aapl_ticker()._fast_info) for s in ("A", "B", "C")}))
    quotes = market.get_quotes(["A", "B", "C"])
    assert all(quote is not None for quote in quotes.values())
    assert seen["A"] == threading.current_thread().name  # cold start: first symbol on the caller's thread
    assert seen["B"].startswith("ThreadPoolExecutor") and seen["C"].startswith("ThreadPoolExecutor")
    market.clear_caches()
    market.get_quotes(["A"])
    assert seen["A"].startswith("ThreadPoolExecutor")  # warmed: everything goes through the pool


def test_configure_yf_sets_cache_dir_and_swallows_errors(monkeypatch, tmp_path: Path) -> None:
    cache_dir = tmp_path / "yf_cache"
    monkeypatch.setattr(market, "YF_CACHE_DIR", cache_dir)
    calls: list[str] = []
    warmed: list[str] = []
    fake_cache = SimpleNamespace(get_tz_cache=lambda: warmed.append("tz"), get_cookie_cache=lambda: warmed.append("cookie"))
    market._configure_yf(SimpleNamespace(set_tz_cache_location=calls.append, cache=fake_cache))
    assert calls == [str(cache_dir)] and cache_dir.is_dir() and warmed == ["tz", "cookie"]
    market._configure_yf(SimpleNamespace(set_tz_cache_location=calls.append))  # no cache module: still fine
    assert len(calls) == 2

    def boom(_: str) -> None:
        raise RuntimeError("no")

    market._configure_yf(SimpleNamespace(set_tz_cache_location=boom))  # must not raise


def test_get_profile(install) -> None:
    info = {"shortName": "Apple Inc.", "sector": "Technology", "industry": "Consumer Electronics", "marketCap": 3.0e12, "averageVolume": 55_000_000}
    fake = install(FakeYF({"AAPL": FakeTicker("AAPL", info=info), "ZZZZ": FakeTicker("ZZZZ", info={"trailingPegRatio": None}), "ERR": FakeTicker("ERR", info=RuntimeError("no"))}))
    profile = market.get_profile("aapl")
    assert profile is not None
    assert (profile.symbol, profile.name, profile.sector, profile.industry) == ("AAPL", "Apple Inc.", "Technology", "Consumer Electronics")
    assert profile.market_cap == 3.0e12 and profile.avg_volume == 55_000_000
    assert market.get_profile("ZZZZ") is None
    assert market.get_profile("ERR") is None
    assert market.get_profile("") is None
    assert market.get_profile("AAPL") is profile and fake.ticker_calls == 3


def test_get_history_returns_drawdown_and_volume_ratio(install) -> None:
    values = [100.0 + i for i in range(70)]
    values[-1] = 150.0  # pull the last close below the high (168) for a real drawdown
    volumes = [100.0] * 60 + [200.0] * 10
    fake = install(FakeYF(frame=_frame(values, "AAPL", volumes)))
    history = market.get_history("aapl")
    assert history is not None and history.symbol == "AAPL"
    assert fake.download_calls == [("AAPL", {"period": "6mo", "interval": "1d", "auto_adjust": True, "progress": False, "threads": False})]
    assert history.ret_1w == pytest.approx((150.0 / values[-6] - 1) * 100)
    assert history.ret_1m == pytest.approx((150.0 / values[-22] - 1) * 100)
    assert history.ret_3m == pytest.approx((150.0 / values[-64] - 1) * 100)
    assert history.ret_6m == pytest.approx(50.0)
    assert history.drawdown_from_high_pct == pytest.approx((150.0 / 168.0 - 1) * 100)
    assert history.volume_ratio_10d_vs_6m == pytest.approx(200.0 / (8000.0 / 70))
    assert history.as_of.endswith("+00:00")
    assert "closes" not in history.model_dump() and "_closes" not in history.model_dump()


def test_history_return_since(install) -> None:
    values = [100.0 + i for i in range(30)]  # sessions start Thu 2026-01-01
    install(FakeYF(frame=_frame(values, "AAPL")))
    history = market.get_history("AAPL")
    assert history.return_since("2026-01-01") == pytest.approx(history.ret_6m)
    assert history.return_since("2026-01-03") == pytest.approx((values[-1] / values[2] - 1) * 100)  # Sat -> Mon 01-05
    assert history.return_since("2026-01-05T14:30:00Z") == pytest.approx((values[-1] / values[2] - 1) * 100)
    assert history.return_since("2025-12-31") is None  # before the window
    assert history.return_since("2099-01-01") is None  # after the window
    assert history.return_since("garbage") is None


def test_get_history_short_window_and_flat_columns(install) -> None:
    install(FakeYF(frame=_frame([10.0, 11.0, float("nan"), 12.0])))
    history = market.get_history("X", period="1mo")
    assert history is not None
    assert history.ret_1w is None and history.ret_1m is None and history.ret_3m is None
    assert history.ret_6m == pytest.approx(20.0) and history.drawdown_from_high_pct == 0.0
    assert history.volume_ratio_10d_vs_6m is None  # fewer than 11 sessions


def test_get_history_failures_to_none(install) -> None:
    fake = install(FakeYF(frame=pd.DataFrame()))
    assert market.get_history("EMPTY") is None
    fake.frame = None
    assert market.get_history("NONE") is None
    fake.frame = RuntimeError("download failed")
    assert market.get_history("BOOM") is None
    assert market.get_history("") is None
    assert "download failed" in market.status()["last_error"]


def test_get_history_batch_single_download(install) -> None:
    apple = [100.0 + i for i in range(30)]
    spy = [400.0 - i for i in range(30)]
    fake = install(FakeYF(frame=_multi_frame({"AAPL": (apple, [1.0] * 30), "SPY": (spy, [1.0] * 30)})))
    result = market.get_history_batch(["aapl", "SPY", "NOPE"])
    assert [call[0] for call in fake.download_calls] == ["AAPL SPY NOPE"]
    assert result["AAPL"].ret_6m == pytest.approx(29.0)
    assert result["SPY"].ret_6m == pytest.approx((371.0 / 400.0 - 1) * 100)
    assert result["NOPE"] is None
    assert market.get_history("SPY") is result["SPY"]  # served from the shared cache
    assert len(fake.download_calls) == 1 and market.status()["ok"] is True


def test_get_history_cache_keyed_by_period(install) -> None:
    fake = install(FakeYF(frame=_frame([1.0, 2.0])))
    first = market.get_history("AAPL")
    assert market.get_history("AAPL") is first
    market.get_history("AAPL", period="1y")
    assert [call[1]["period"] for call in fake.download_calls] == ["6mo", "1y"]


def test_async_wrappers(install) -> None:
    info = {"longName": "Apple Inc."}
    install(FakeYF({"AAPL": FakeTicker("AAPL", _aapl_ticker()._fast_info, info=info)}, frame=_frame([1.0, 2.0])))

    async def run() -> tuple[Any, Any, Any, Any]:
        return (
            await market.aget_quotes(["AAPL"]),
            await market.aget_profile("AAPL"),
            await market.aget_history("AAPL"),
            await market.aget_history_batch(["AAPL"]),
        )

    quotes, profile, history, batch = asyncio.run(run())
    assert quotes["AAPL"].price == 200.0 and profile.name == "Apple Inc." and history.ret_6m == 100.0
    assert batch["AAPL"] is history


@pytest.mark.parametrize(("code", "expected"), [("NMS", True), ("nyq", True), ("ASE", True), ("BATS", True), ("LSE", False), (None, False), ("", False)])
def test_is_us_exchange_code(code: str | None, expected: bool) -> None:
    assert market.is_us_exchange_code(code) is expected


def test_import_does_not_import_yfinance() -> None:
    import importlib
    import sys

    saved = {name: sys.modules.pop(name) for name in list(sys.modules) if name == "yfinance" or name.startswith("yfinance.")}
    try:
        importlib.reload(market)
        assert "yfinance" not in sys.modules
    finally:
        sys.modules.update(saved)
        importlib.reload(market)


@pytest.mark.live
def test_live_quotes_and_history() -> None:
    quotes = market.get_quotes(["AAPL", "SHEL", "ZZZZZZZZQQ"])
    apple = quotes["AAPL"]
    assert apple is not None and apple.price is not None and apple.price > 0
    assert apple.currency == "USD" and market.is_us_exchange_code(apple.exchange)
    assert apple.pct_of_52w_range is None or 0 <= apple.pct_of_52w_range <= 100
    shell = quotes["SHEL"]  # ADR whose fast_info can fail; served via fast_info or the history fallback
    assert shell is not None and shell.price is not None and shell.price > 0
    assert shell.source in {"yahoo", "yahoo-history"}
    assert quotes["ZZZZZZZZQQ"] is None
    batch = market.get_history_batch(["AAPL", "SPY"])
    assert batch["AAPL"] is not None and batch["SPY"] is not None
    assert not math.isnan(batch["AAPL"].ret_1w or 0.0) and batch["SPY"].volume_ratio_10d_vs_6m is not None
    assert batch["AAPL"].return_since("2099-01-01") is None
    assert market.status()["ok"] is True and market.YF_CACHE_DIR.is_dir()
