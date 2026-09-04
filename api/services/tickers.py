"""SEC ticker directory: disk/snapshot/memory cache, normalization, validation, search, and name checks."""

import json
import logging
import os
import re
import threading
import time
from datetime import datetime, timezone
from functools import lru_cache
from pathlib import Path
from typing import Any

import httpx

from api.schemas.market import TickerMatch

logger = logging.getLogger(__name__)

SEC_TICKERS_URL = "https://www.sec.gov/files/company_tickers_exchange.json"
DEFAULT_USER_AGENT = "catalyst-researcher (contact: ryan@barzion.net)"
US_EXCHANGES: frozenset[str] = frozenset({"Nasdaq", "NYSE", "CBOE"})
CACHE_MAX_AGE_S = 7 * 24 * 3600
RETRY_INTERVAL_S = 3600
DOWNLOAD_TIMEOUT_S = 20.0
PROJECT_ROOT = Path(__file__).resolve().parents[2]
CACHE_PATH = PROJECT_ROOT / "data" / "sec_tickers.json"
SNAPSHOT_PATH = PROJECT_ROOT / "api" / "data" / "sec_tickers_snapshot.json"

_REQUIRED_FIELDS = ("cik", "name", "ticker", "exchange")
_FUND_RE = re.compile(r"\b(ETF|ETN|SPDR|ISHARES|FUND|PORTFOLIO)\b", re.IGNORECASE)
_TRUST_RE = re.compile(r"\bTRUST\b", re.IGNORECASE)
_CORPORATE_RE = re.compile(r"\b(BANK|BANCORP|FINANCIAL|CORP|INC|INCORPORATED)\b", re.IGNORECASE)
_NON_ALNUM_RE = re.compile(r"[^a-z0-9]+")
_MIN_COMPACT_LEN = 5  # whitespace-free containment needs this many chars so "meta" cannot match "metallurgical"
_NAME_SUFFIXES = frozenset(
    {
        "inc", "corp", "corporation", "co", "company", "holdings", "holding", "plc", "ltd", "limited",
        "group", "class", "common", "stock", "the", "sa", "nv", "ag", "se",
    }
)

# In-memory cache: ticker -> match, where it came from, the wall-clock timestamp of that data,
# the monotonic time of the last load attempt (throttles retries), and the background refresh thread.
_lock = threading.RLock()
_by_ticker: dict[str, TickerMatch] = {}
_loaded_from = "none"
_loaded_from_ts: float | None = None
_last_attempt: float | None = None
_refresh_thread: threading.Thread | None = None


def normalize_symbol(symbol: str) -> str:
    """Uppercase, strip whitespace and a leading '$', and map '.' to '-' (BRK.B -> BRK-B)."""
    cleaned = (symbol or "").strip().lstrip("$").strip().upper()
    return cleaned.replace(".", "-")


def count() -> int:
    """Number of SEC rows currently loaded in memory (0 if nothing loaded yet); never loads."""
    return len(_by_ticker)


def status() -> dict[str, Any]:
    """Directory health for /health: {count, loaded_from, fetched_at}; never loads."""
    fetched_at = None
    if _loaded_from_ts is not None:
        fetched_at = datetime.fromtimestamp(_loaded_from_ts, tz=timezone.utc).isoformat(timespec="seconds")
    return {"count": len(_by_ticker), "loaded_from": _loaded_from, "fetched_at": fetched_at}


def reset() -> None:
    """Wait for any background refresh, then drop the in-memory directory so the next call reloads (tests)."""
    global _by_ticker, _loaded_from, _loaded_from_ts, _last_attempt, _refresh_thread
    thread = _refresh_thread
    if thread is not None and thread.is_alive():
        thread.join(timeout=DOWNLOAD_TIMEOUT_S + 5)
    with _lock:
        _by_ticker = {}
        _loaded_from = "none"
        _loaded_from_ts = None
        _last_attempt = None
        _refresh_thread = None


def ensure_loaded(force: bool = False) -> bool:
    """Load from a fresh disk cache, else network, else the committed snapshot, else a stale cache; True if data exists."""
    with _lock:
        if _by_ticker and not force and not _needs_refresh():
            return True
        return _refresh(force)


def _refresh(force: bool) -> bool:
    """Reload from the sources (caller holds _lock); keeps existing data when nothing better is available."""
    global _by_ticker, _loaded_from, _loaded_from_ts, _last_attempt
    _last_attempt = time.monotonic()
    payload, source_ts, source = _load_payload(CACHE_PATH, SNAPSHOT_PATH, force)
    parsed = _parse(payload) if payload is not None else {}
    if not parsed:
        return bool(_by_ticker)
    _by_ticker, _loaded_from, _loaded_from_ts = parsed, source, source_ts
    logger.info("SEC ticker directory loaded from %s: %d symbols", source, len(parsed))
    return True


def load_snapshot() -> bool:
    """Synchronously load the committed snapshot into memory if nothing is loaded yet; never touches the network."""
    global _by_ticker, _loaded_from, _loaded_from_ts
    with _lock:
        if _by_ticker:
            return True
        payload = _read_json(SNAPSHOT_PATH) if SNAPSHOT_PATH.exists() else None
        parsed = _parse(payload) if payload is not None else {}
        if not parsed:
            return False
        _by_ticker, _loaded_from, _loaded_from_ts = parsed, "snapshot", SNAPSHOT_PATH.stat().st_mtime
        logger.info("SEC ticker snapshot loaded: %d symbols (refresh pending)", len(parsed))
        return True


def lookup(symbol: str) -> TickerMatch | None:
    """Directory row for a symbol on any exchange (OTC included), or None if unknown."""
    key = normalize_symbol(symbol)
    return _directory().get(key) if key else None


def is_us_listed(symbol: str) -> bool:
    """True when the symbol is known and listed on Nasdaq, NYSE, or CBOE."""
    return _is_us(lookup(symbol))


def validate(symbols: list[str]) -> dict[str, TickerMatch | None]:
    """Map each normalized symbol to its US-listed match; None means unknown, OTC, or unlisted."""
    directory = _directory()
    out: dict[str, TickerMatch | None] = {}
    for raw in symbols:
        key = normalize_symbol(raw)
        if key and key not in out:
            match = directory.get(key)
            out[key] = match if _is_us(match) else None
    return out


def search(query: str, limit: int = 8) -> list[TickerMatch]:
    """US-listed matches: ticker-prefix hits first (shortest ticker first), then name substrings."""
    prefix = normalize_symbol(query)
    needle = (query or "").strip().lower()
    if not prefix or limit <= 0:
        return []
    directory = _directory()
    by_ticker = sorted(
        (m for t, m in directory.items() if t.startswith(prefix) and _is_us(m)),
        key=lambda m: (len(m.ticker), m.ticker),
    )
    seen = {m.ticker for m in by_ticker}
    compact_needle = "".join(_name_tokens(query))
    by_name = sorted(
        (m for m in directory.values() if m.ticker not in seen and _is_us(m) and _name_hit(m.name, needle, compact_needle)),
        key=lambda m: (len(m.name), m.name),
    )
    return (by_ticker + by_name)[:limit]


def _name_hit(name: str, needle: str, compact_needle: str) -> bool:
    """Substring on the raw lower-cased name, or on the suffix-stripped whitespace-free form (exxon mobil ~ exxonmobil)."""
    if needle in name.lower():
        return True
    return len(compact_needle) >= _MIN_COMPACT_LEN and compact_needle in _compact_name(name)


@lru_cache(maxsize=32768)
def _compact_name(name: str) -> str:
    """Suffix-stripped, whitespace-free, lower-cased form of a company name (cached per distinct name)."""
    return "".join(_name_tokens(name))


def is_operating_company(match: TickerMatch) -> bool:
    """False for ETF/ETN/SPDR/iShares/fund/portfolio names, or trusts lacking a corporate marker (bank/corp/inc)."""
    name = match.name or ""
    if _FUND_RE.search(name):
        return False
    return not (_TRUST_RE.search(name) and not _CORPORATE_RE.search(name))


def name_matches(match: TickerMatch, company_name: str) -> bool:
    """Fuzzy check that an SEC row and a free-text company name refer to the same company.

    Rule: lowercase both, strip punctuation and corporate suffixes (inc, corp, co, holdings, plc, ...).
    True when one normalized name contains the other at token boundaries ("lockheed martin" in
    "lockheed martin"), or when the whitespace-free forms are equal or one (>= 5 chars) is a prefix of /
    contained in the other ("exxonmobil" ~ "exxon mobil corporation"); else when they share distinctive
    tokens (len >= 3): one shared token is enough unless both names have two or more tokens, in which
    case two shared tokens are required (so "constellation brands" vs "constellation energy" is False).
    Callers fall back to search() on False.
    """
    left, right = _name_tokens(match.name), _name_tokens(company_name)
    if not left or not right:
        return False
    if _phrase_contains(left, right) or _compact_contains("".join(left), "".join(right)):
        return True
    shared = {t for t in left if len(t) >= 3} & {t for t in right if len(t) >= 3}
    needed = 2 if len(left) >= 2 and len(right) >= 2 else 1
    return len(shared) >= needed


def _name_tokens(text: str) -> list[str]:
    """Lowercase, split on punctuation/whitespace, and drop corporate suffix words."""
    return [t for t in _NON_ALNUM_RE.split((text or "").lower()) if t and t not in _NAME_SUFFIXES]


def _phrase_contains(left: list[str], right: list[str]) -> bool:
    """True when one token sequence appears whole, at token boundaries, inside the other."""
    a = " " + " ".join(left) + " "
    b = " " + " ".join(right) + " "
    return a in b or b in a


def _compact_contains(a: str, b: str) -> bool:
    """True when the whitespace-free names are equal, or the shorter (>= 5 chars) is a prefix of / inside the longer."""
    short, long_ = sorted((a, b), key=len)
    return bool(short) and (short == long_ or (len(short) >= _MIN_COMPACT_LEN and short in long_))


def _is_us(match: TickerMatch | None) -> bool:
    """True when the match exists and its exchange is one of US_EXCHANGES."""
    return match is not None and match.exchange in US_EXCHANGES


def _directory() -> dict[str, TickerMatch]:
    """Current in-memory directory: loads synchronously only when empty; stale data is refreshed in the background."""
    if not _by_ticker:
        ensure_loaded()
    elif _needs_refresh():
        _refresh_in_background()
    return _by_ticker


def _refresh_in_background() -> None:
    """Start at most one daemon-thread refresh, claiming the retry slot so concurrent requests do not pile up."""
    global _last_attempt, _refresh_thread
    with _lock:
        if not _needs_refresh() or (_refresh_thread is not None and _refresh_thread.is_alive()):
            return
        _last_attempt = time.monotonic()
        _refresh_thread = threading.Thread(target=_locked_refresh, name="sec-tickers-refresh", daemon=True)
        _refresh_thread.start()


def _locked_refresh() -> None:
    """Background-thread body: refresh under the lock; never raises."""
    try:
        with _lock:
            _refresh(force=False)
    except Exception as exc:  # noqa: BLE001
        logger.warning("background SEC ticker refresh failed: %s", exc)


def _needs_refresh() -> bool:
    """True when memory holds stale data (older than max age, or the snapshot) and a retry is not throttled."""
    stale = (
        _loaded_from == "snapshot"
        or _loaded_from_ts is None
        or (time.time() - _loaded_from_ts) > CACHE_MAX_AGE_S
    )
    if not stale:
        return False
    return _last_attempt is None or (time.monotonic() - _last_attempt) > RETRY_INTERVAL_S


def _load_payload(cache: Path, snapshot: Path, force: bool) -> tuple[dict[str, Any] | None, float | None, str]:
    """Return (payload, data_timestamp, source) trying fresh disk cache, network, snapshot, then stale cache."""
    age = _cache_age_s(cache)
    if not force and age is not None and age <= CACHE_MAX_AGE_S:
        cached = _read_json(cache)
        if cached is not None:
            return cached, time.time() - age, "disk"
    try:
        payload = _download()
    except Exception as exc:  # noqa: BLE001 - any failure degrades to the fallbacks below
        logger.warning("SEC ticker download failed: %s", exc)
    else:
        _write_cache(cache, payload)
        return payload, time.time(), "network"
    for source, path in (("snapshot", snapshot), ("disk", cache)):
        fallback = _read_json(path) if path.exists() else None
        if fallback is not None:
            logger.warning("using %s SEC ticker data from %s", source, path)
            return fallback, path.stat().st_mtime, source
    logger.error("no SEC ticker data available (download failed; no snapshot at %s, no cache at %s)", snapshot, cache)
    return None, None, "none"


def _user_agent() -> str:
    """User-Agent for SEC requests, from SEC_USER_AGENT or the project default."""
    return os.environ.get("SEC_USER_AGENT") or DEFAULT_USER_AGENT


def _download() -> dict[str, Any]:
    """Fetch the SEC ticker file; raises on any HTTP or payload-shape problem."""
    headers = {"User-Agent": _user_agent(), "Accept": "application/json"}
    with httpx.Client(timeout=DOWNLOAD_TIMEOUT_S, headers=headers, follow_redirects=True) as client:
        response = client.get(SEC_TICKERS_URL)
        response.raise_for_status()
        payload = response.json()
    if not isinstance(payload, dict) or not isinstance(payload.get("data"), list):
        raise ValueError("unexpected SEC ticker payload shape")
    return payload


def _cache_age_s(path: Path) -> float | None:
    """Age of the disk cache in seconds, or None if it does not exist."""
    try:
        return max(0.0, time.time() - path.stat().st_mtime)
    except OSError:
        return None


def _read_json(path: Path) -> dict[str, Any] | None:
    """Parse a JSON file, or None if unreadable or malformed."""
    try:
        with path.open("r", encoding="utf-8") as handle:
            payload = json.load(handle)
    except (OSError, ValueError) as exc:
        logger.warning("could not read SEC ticker file %s: %s", path, exc)
        return None
    return payload if isinstance(payload, dict) else None


def _write_cache(path: Path, payload: dict[str, Any]) -> None:
    """Atomically write the payload to the disk cache, creating the directory as needed."""
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(".tmp")
        tmp.write_text(json.dumps(payload, separators=(",", ":")), encoding="utf-8")
        os.replace(tmp, path)
    except OSError as exc:
        logger.warning("could not write SEC ticker cache %s: %s", path, exc)


def _parse(payload: dict[str, Any]) -> dict[str, TickerMatch]:
    """Convert the SEC {'fields': [...], 'data': [[...]]} payload into ticker -> TickerMatch."""
    fields = list(payload.get("fields") or [])
    try:
        index = {name: fields.index(name) for name in _REQUIRED_FIELDS}
    except ValueError:
        logger.warning("SEC ticker payload missing fields: have %s", fields)
        return {}
    out: dict[str, TickerMatch] = {}
    for row in payload.get("data") or []:
        match = _row_to_match(row, index)
        if match is not None and match.ticker not in out:
            out[match.ticker] = match
    return out


def _row_to_match(row: Any, index: dict[str, int]) -> TickerMatch | None:
    """Build a TickerMatch from one data row, or None if the row is malformed."""
    try:
        ticker = normalize_symbol(str(row[index["ticker"]] or ""))
        if not ticker:
            return None
        cik_raw = row[index["cik"]]
        exchange = row[index["exchange"]]
        return TickerMatch(
            ticker=ticker,
            name=str(row[index["name"]] or "").strip(),
            exchange=str(exchange) if exchange else None,
            cik=int(cik_raw) if cik_raw not in (None, "") else None,
        )
    except (IndexError, TypeError, ValueError):
        return None
