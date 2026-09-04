"""Unit tests for api.services.tickers (offline via a fixture payload) plus one live SEC download."""

import json
import os
import threading
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import pytest

from api.schemas.market import TickerMatch
from api.services import tickers

REAL_SNAPSHOT = tickers.SNAPSHOT_PATH

FIXTURE: dict[str, Any] = {
    "fields": ["cik", "name", "ticker", "exchange"],
    "data": [
        [320193, "Apple Inc.", "AAPL", "Nasdaq"],
        [1418121, "Apple Hospitality REIT, Inc.", "APLE", "NYSE"],
        [1067983, "BERKSHIRE HATHAWAY INC", "BRK-B", "NYSE"],
        [19617, "JPMORGAN CHASE & CO", "JPM", "NYSE"],
        [1592386, "Cboe Global Markets, Inc.", "CBOE", "CBOE"],
        [1111, "Pink Sheet Apple Growers", "OTCX", "OTC"],
        [2222, "Nullex Holdings", "NULX", None],
        [3333, "Applied Materials", "AMAT", "Nasdaq"],
        [34088, "ExxonMobil Holdings Corp", "XOM", "NYSE"],
    ],
}


def _failing_download() -> dict[str, Any]:
    raise RuntimeError("SEC is down")


def _age_file(path: Path, seconds: float) -> float:
    old = time.time() - seconds
    os.utime(path, (old, old))
    return old


@pytest.fixture
def cache_path(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Point disk cache and snapshot at temp paths (neither exists yet) and reset memory."""
    path = tmp_path / "data" / "sec_tickers.json"
    monkeypatch.setattr(tickers, "CACHE_PATH", path)
    monkeypatch.setattr(tickers, "SNAPSHOT_PATH", tmp_path / "api_data" / "sec_tickers_snapshot.json")
    tickers.reset()
    yield path
    tickers.reset()


@pytest.fixture
def snapshot_path(cache_path: Path) -> Path:
    """Write the fixture as the committed snapshot."""
    path = tickers.SNAPSHOT_PATH
    path.parent.mkdir(parents=True)
    path.write_text(json.dumps(FIXTURE, separators=(",", ":")), encoding="utf-8")
    return path


@pytest.fixture
def downloader(monkeypatch: pytest.MonkeyPatch) -> dict[str, int]:
    """Replace the network downloader with the fixture payload and count calls."""
    calls = {"n": 0}

    def fake_download() -> dict[str, Any]:
        calls["n"] += 1
        return json.loads(json.dumps(FIXTURE))

    monkeypatch.setattr(tickers, "_download", fake_download)
    return calls


@pytest.fixture
def loaded(cache_path: Path, downloader: dict[str, int]) -> dict[str, int]:
    """Directory loaded from the fixture via the fake downloader."""
    assert tickers.ensure_loaded() is True
    return downloader


@pytest.mark.parametrize(
    ("raw", "expected"),
    [(" $brk.b ", "BRK-B"), ("aapl", "AAPL"), ("$MSFT", "MSFT"), ("BRK-B", "BRK-B"), ("", ""), ("   ", "")],
)
def test_normalize_symbol(raw: str, expected: str) -> None:
    assert tickers.normalize_symbol(raw) == expected


def test_lookup_any_exchange(loaded: dict[str, int]) -> None:
    apple = tickers.lookup("aapl")
    assert apple is not None
    assert (apple.ticker, apple.name, apple.exchange, apple.cik) == ("AAPL", "Apple Inc.", "Nasdaq", 320193)
    assert tickers.lookup("brk.b").ticker == "BRK-B"
    assert tickers.lookup("OTCX").exchange == "OTC"
    assert tickers.lookup("NULX").exchange is None
    assert tickers.lookup("ZZZZ") is None
    assert tickers.lookup("") is None


def test_is_us_listed(loaded: dict[str, int]) -> None:
    assert tickers.is_us_listed("AAPL") is True
    assert tickers.is_us_listed("$brk.b") is True
    assert tickers.is_us_listed("CBOE") is True
    assert tickers.is_us_listed("OTCX") is False
    assert tickers.is_us_listed("NULX") is False
    assert tickers.is_us_listed("ZZZZ") is False


def test_validate_normalizes_and_filters(loaded: dict[str, int]) -> None:
    result = tickers.validate(["aapl", "$brk.b", "otcx", "nulx", "zzzz", "", "AAPL"])
    assert list(result) == ["AAPL", "BRK-B", "OTCX", "NULX", "ZZZZ"]
    assert result["AAPL"].cik == 320193
    assert result["BRK-B"].exchange == "NYSE"
    assert result["OTCX"] is None
    assert result["NULX"] is None
    assert result["ZZZZ"] is None


def test_search_prefix_then_name_us_only(loaded: dict[str, int]) -> None:
    assert [m.ticker for m in tickers.search("aa")] == ["AAPL"]
    # ticker-prefix hit (APLE) first, then name substrings ordered by name length (Apple Inc. < Applied Materials)
    assert [m.ticker for m in tickers.search("ap")] == ["APLE", "AAPL", "AMAT"]
    by_name = tickers.search("apple")
    assert [m.ticker for m in by_name] == ["AAPL", "APLE"]  # OTC 'Pink Sheet Apple Growers' excluded
    assert [m.ticker for m in tickers.search("a", limit=2)] == ["AAPL", "AMAT"]  # prefix hits sorted by ticker
    assert tickers.search("") == []
    assert tickers.search("aapl", limit=0) == []
    assert tickers.search("otcx") == []


def test_search_matches_whitespace_free_names(loaded: dict[str, int]) -> None:
    assert [m.ticker for m in tickers.search("Exxon Mobil Corporation")] == ["XOM"]
    assert [m.ticker for m in tickers.search("exxonmobil")] == ["XOM"]
    assert [m.ticker for m in tickers.search("Exxon Mobil")] == ["XOM"]
    assert tickers.search("Mobil Chase") == []  # compact 'mobilchase' is in nothing; raw substring neither


def test_count_and_status_before_and_after_load(cache_path: Path, downloader: dict[str, int]) -> None:
    assert tickers.count() == 0
    assert tickers.status() == {"count": 0, "loaded_from": "none", "fetched_at": None}
    tickers.ensure_loaded()
    state = tickers.status()
    assert tickers.count() == len(FIXTURE["data"]) == state["count"]
    assert state["loaded_from"] == "network"
    fetched = datetime.fromisoformat(state["fetched_at"])
    assert abs((datetime.now(timezone.utc) - fetched).total_seconds()) < 60


def test_download_writes_cache_and_is_reused(cache_path: Path, downloader: dict[str, int]) -> None:
    assert not cache_path.parent.exists()
    assert tickers.ensure_loaded() is True
    assert downloader["n"] == 1
    assert json.loads(cache_path.read_text(encoding="utf-8"))["fields"] == FIXTURE["fields"]
    assert tickers.ensure_loaded() is True
    tickers.lookup("AAPL")
    assert downloader["n"] == 1
    tickers.reset()  # fresh process: fresh disk cache is used, no download
    assert tickers.ensure_loaded() is True
    assert downloader["n"] == 1
    assert tickers.status()["loaded_from"] == "disk"


def test_stale_cache_triggers_refresh(cache_path: Path, downloader: dict[str, int]) -> None:
    cache_path.parent.mkdir(parents=True)
    cache_path.write_text(json.dumps(FIXTURE), encoding="utf-8")
    old = _age_file(cache_path, tickers.CACHE_MAX_AGE_S + 3600)
    assert tickers.ensure_loaded() is True
    assert downloader["n"] == 1
    assert cache_path.stat().st_mtime > old + 60
    assert tickers.status()["loaded_from"] == "network"


def test_download_failure_uses_stale_cache_without_retry_storm(cache_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    cache_path.parent.mkdir(parents=True)
    cache_path.write_text(json.dumps(FIXTURE), encoding="utf-8")
    old = _age_file(cache_path, tickers.CACHE_MAX_AGE_S + 3600)
    calls = {"n": 0}

    def failing_download() -> dict[str, Any]:
        calls["n"] += 1
        raise RuntimeError("SEC is down")

    monkeypatch.setattr(tickers, "_download", failing_download)
    assert tickers.ensure_loaded() is True
    assert tickers.lookup("AAPL") is not None
    assert calls["n"] == 1
    state = tickers.status()
    assert state["loaded_from"] == "disk"
    assert abs(datetime.fromisoformat(state["fetched_at"]).timestamp() - old) < 5
    tickers.lookup("JPM")  # stale data must not trigger a retry on every request
    tickers.validate(["AAPL"])
    assert calls["n"] == 1


def test_snapshot_used_when_network_fails_without_cache(snapshot_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(tickers, "_download", _failing_download)
    assert tickers.ensure_loaded() is True
    state = tickers.status()
    assert state["loaded_from"] == "snapshot" and state["count"] == len(FIXTURE["data"])
    assert abs(datetime.fromisoformat(state["fetched_at"]).timestamp() - snapshot_path.stat().st_mtime) < 5
    assert tickers.lookup("AAPL").cik == 320193
    assert tickers.ensure_loaded() is True  # throttled: no second attempt yet, still served


def test_snapshot_preferred_over_stale_cache(snapshot_path: Path, cache_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    cache_path.parent.mkdir(parents=True)
    cache_path.write_text(json.dumps(FIXTURE), encoding="utf-8")
    _age_file(cache_path, tickers.CACHE_MAX_AGE_S + 3600)
    monkeypatch.setattr(tickers, "_download", _failing_download)
    assert tickers.ensure_loaded() is True
    assert tickers.status()["loaded_from"] == "snapshot"


def test_snapshot_is_refreshed_from_network_when_it_returns(snapshot_path: Path, downloader: dict[str, int], monkeypatch: pytest.MonkeyPatch) -> None:
    good_download = tickers._download
    monkeypatch.setattr(tickers, "_download", _failing_download)
    assert tickers.ensure_loaded() is True and tickers.status()["loaded_from"] == "snapshot"
    monkeypatch.setattr(tickers, "_download", good_download)
    monkeypatch.setattr(tickers, "RETRY_INTERVAL_S", -1)  # retry window elapsed
    assert tickers.ensure_loaded() is True
    assert downloader["n"] == 1 and tickers.status()["loaded_from"] == "network"


def test_stale_directory_refreshes_in_background_without_blocking_lookups(snapshot_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    release = threading.Event()
    calls = {"n": 0}

    def slow_download() -> dict[str, Any]:
        calls["n"] += 1
        assert release.wait(5)
        return json.loads(json.dumps(FIXTURE))

    monkeypatch.setattr(tickers, "_download", slow_download)
    assert tickers.load_snapshot() is True
    started = time.perf_counter()
    assert tickers.lookup("AAPL").cik == 320193  # served from the snapshot while the refresh runs
    assert time.perf_counter() - started < 1.0
    assert tickers.status()["loaded_from"] == "snapshot"
    tickers.lookup("JPM")  # throttled: no second refresh
    release.set()
    tickers._refresh_thread.join(timeout=5)
    assert calls["n"] == 1 and tickers.status()["loaded_from"] == "network"


def test_no_cache_and_download_failure_never_raises(cache_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(tickers, "_download", _failing_download)
    assert tickers.ensure_loaded() is False
    assert tickers.count() == 0
    assert tickers.status() == {"count": 0, "loaded_from": "none", "fetched_at": None}
    assert tickers.lookup("AAPL") is None
    assert tickers.is_us_listed("AAPL") is False
    assert tickers.validate(["AAPL", "MSFT"]) == {"AAPL": None, "MSFT": None}
    assert tickers.search("apple") == []


def test_malformed_payload_is_ignored(cache_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(tickers, "_download", lambda: {"fields": ["cik", "name"], "data": [[1, "x"]]})
    assert tickers.ensure_loaded() is False
    assert tickers.lookup("AAPL") is None


def test_committed_snapshot_is_compact_and_parses() -> None:
    text = REAL_SNAPSHOT.read_text(encoding="utf-8")
    assert "\n" not in text.strip() and ": " not in text[:200]
    directory = tickers._parse(json.loads(text))
    assert len(directory) > 5000
    assert directory["AAPL"].cik == 320193 and directory["AAPL"].exchange == "Nasdaq"


def test_load_snapshot_is_offline_idempotent_and_upgrades_later(snapshot_path: Path, downloader: dict[str, int]) -> None:
    assert tickers.load_snapshot() is True
    assert downloader["n"] == 0  # never touches the network
    assert tickers.status()["loaded_from"] == "snapshot" and tickers.count() == len(FIXTURE["data"])
    assert tickers.load_snapshot() is True and downloader["n"] == 0  # already loaded: no re-parse, no network
    assert tickers.ensure_loaded() is True  # startup refresh upgrades the snapshot
    assert downloader["n"] == 1 and tickers.status()["loaded_from"] == "network"
    assert tickers.lookup("AAPL").cik == 320193


def test_load_snapshot_without_file_is_false(cache_path: Path, downloader: dict[str, int]) -> None:
    assert tickers.load_snapshot() is False
    assert downloader["n"] == 0 and tickers.count() == 0 and tickers.status()["loaded_from"] == "none"


def test_load_snapshot_real_file_is_fast(cache_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    calls = {"n": 0}

    def offline_download() -> dict[str, Any]:
        calls["n"] += 1
        raise RuntimeError("offline")

    monkeypatch.setattr(tickers, "_download", offline_download)
    monkeypatch.setattr(tickers, "SNAPSHOT_PATH", REAL_SNAPSHOT)
    started = time.perf_counter()
    assert tickers.load_snapshot() is True
    assert time.perf_counter() - started < 1.0
    assert tickers.count() > 5000 and calls["n"] == 0
    # lookups answer from the snapshot immediately; the background refresh they trigger fails harmlessly
    assert tickers.is_us_listed("AAPL") is True
    assert tickers.is_operating_company(tickers.lookup("SPY")) is False


@pytest.mark.parametrize(
    ("name", "expected"),
    [
        ("SPDR S&P 500 ETF TRUST", False),
        ("SPDR GOLD TRUST", False),
        ("United States Oil Fund, LP", False),
        ("INVESCO QQQ TRUST, SERIES 1", False),
        ("iShares Silver Trust", False),
        ("Vanguard Total Market ETF", False),
        ("Global X Portfolio Series", False),
        ("NORTHERN TRUST CORP", True),
        ("DIGITAL REALTY TRUST, INC.", True),
        ("Healthcare Realty Trust Inc", True),
        ("Apple Inc.", True),
        ("Fundamental Global Inc", True),  # 'Fund' only rejects as a whole word
        ("BANK OF AMERICA CORP /DE/", True),
    ],
)
def test_is_operating_company(name: str, expected: bool) -> None:
    assert tickers.is_operating_company(TickerMatch(ticker="X", name=name, exchange="NYSE")) is expected


@pytest.mark.parametrize(
    ("sec_name", "company_name", "expected"),
    [
        ("Lockheed Martin Corp", "Lockheed Martin", True),
        ("CONSTELLATION BRANDS, INC.", "Constellation Energy", False),
        ("CONSTELLATION ENERGY CORP", "Constellation Energy", True),
        ("Apple Inc.", "Apple", True),
        ("Meta Platforms, Inc.", "Meta", True),
        ("JPMORGAN CHASE & CO", "JPMorgan Chase", True),
        ("Tesla, Inc.", "Tesla Motors", True),
        ("General Electric Co", "GE", False),  # substring of a token is not a match
        ("Alphabet Inc.", "Google", False),
        ("Micron Technology, Inc.", "Marvell Technology Group", False),  # one shared token, both multi-token
        ("ExxonMobil Holdings Corp", "Exxon Mobil Corporation", True),  # whitespace-free forms match
        ("EXXON MOBIL CORP", "ExxonMobil", True),
        ("ExxonMobil Holdings Corp", "Mobil", True),  # 5+ chars contained in the compact form
        ("Metallurgical Corp", "Meta", False),  # short compact forms never match by containment
        ("Apple Inc.", "", False),
        ("The Company", "Holdings Inc", False),
    ],
)
def test_name_matches(sec_name: str, company_name: str, expected: bool) -> None:
    assert tickers.name_matches(TickerMatch(ticker="X", name=sec_name), company_name) is expected


@pytest.mark.live
def test_live_sec_download(cache_path: Path) -> None:
    assert tickers.ensure_loaded(force=True) is True
    assert cache_path.exists()
    assert tickers.count() > 5000
    assert tickers.status()["loaded_from"] == "network"
    apple = tickers.lookup("AAPL")
    assert apple is not None and apple.cik == 320193 and apple.exchange == "Nasdaq"
    assert tickers.is_us_listed("AAPL") is True
    assert tickers.validate(["brk.b"])["BRK-B"] is not None
    assert tickers.search("apple")[0].ticker == "AAPL"
    assert tickers.is_operating_company(tickers.lookup("SPY")) is False
    assert tickers.is_operating_company(tickers.lookup("NTRS")) is True
