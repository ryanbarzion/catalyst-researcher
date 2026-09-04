"""End-to-end API tests against api.main.app with FastAPI's TestClient (LLM_MOCK, temp SQLite, no network).

Environment is fixed at module import, before any ``api`` module is loaded, so ``api.core.config``
picks up LLM_MOCK=1 and a temporary DATABASE_URL. If another test module imported ``api`` first
(different collection order), the ``isolated`` fixture rebinds the engine and the LLM settings by
patching module attributes instead, so this file never touches the developer database.

Background jobs: ``TestClient`` used as a context manager runs the app's lifespan on an anyio
portal thread whose event loop keeps running between requests, so ``asyncio.create_task`` jobs
progress while the test thread polls ``GET /jobs/{id}`` with short sleeps. No ``client.portal``
tricks were needed.
"""

from __future__ import annotations

import os
import shutil
import tempfile
import time
from dataclasses import replace
from datetime import datetime, timedelta, timezone
from pathlib import Path

TMP_DIR = Path(tempfile.mkdtemp(prefix="catalyst-api-test-"))
DB_URL = f"sqlite:///{(TMP_DIR / 'catalyst-test.db').as_posix()}"
os.environ["LLM_MOCK"] = "1"
os.environ["DATABASE_URL"] = DB_URL
os.environ["API_TOKEN"] = ""

import pytest  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402
from sqlmodel import create_engine  # noqa: E402

from api.core import database  # noqa: E402
from api.core.config import settings  # noqa: E402
from api.main import app  # noqa: E402
from api.routers import catalysts as catalysts_router  # noqa: E402
from api.routers import health as health_router  # noqa: E402
from api.routers import research as research_router  # noqa: E402
from api.schemas.market import History, Profile, Quote, TickerMatch  # noqa: E402
from api.schemas.news import FeedResult, Headline, SourceCount, Theme, WorldContext  # noqa: E402
from api.services import llm, market, news, tickers  # noqa: E402

NOW = datetime.now(timezone.utc)
state: dict = {}  # values handed from one stage of the flow to the next (tests run in file order)


# --------------------------------------------------------------------------- synthetic world


TITLES = {
    "H1": ("Jobless claims fall to lowest level since mid-May", "Reuters"),
    "H2": ("August jobs report due Friday; economists expect modest growth", "CNBC"),
    "H3": ("Senior administration officials publicly urge Fed to lower rates", "Bloomberg"),
    "H4": ("Pentagon signs seven-year agreements with Lockheed Martin and General Dynamics to triple PAC-3 output", "Defense News"),
    "H5": ("Army launches laser weapon production with large contract award", "Breaking Defense"),
    "H6": ("Pentagon weighs cheaper interceptor competition that could delay large awards", "Reuters"),
    "H7": ("Shell's Jackdaw gas field set to be approved within weeks", "BBC Business"),
    "H8": ("Energy security remains top government priority, minister says", "Guardian"),
    "H9": ("Corridor project to study nuclear-powered container ship routes", "gCaptain"),
    "H10": ("Shipping decarbonization pressure rises as IMO sets new targets", "Reuters"),
}


def _iso(dt: datetime) -> str:
    return dt.isoformat(timespec="seconds").replace("+00:00", "Z")


def build_world_context() -> WorldContext:
    heads = []
    for i, (hid, (title, source)) in enumerate(TITLES.items()):
        heads.append(Headline(id=hid, title=title, source=source, published=_iso(NOW - timedelta(hours=2 + i)), url=f"https://news.example/{hid.lower()}"))
    themes = [Theme(id=f"T{i + 1}", title=h.title, headline_count=1, domains=["news.example"], headline_ids=[h.id]) for i, h in enumerate(heads)]
    sources = sorted({h.source for h in heads})
    return WorldContext(
        fetched_at=_iso(NOW),
        window_hours=72,
        headline_count=len(heads),
        source_count=len(sources),
        sources=[SourceCount(name=s, count=sum(1 for h in heads if h.source == s)) for s in sources],
        themes=themes,
        headlines=heads,
        feeds=[FeedResult(name=s, url=f"https://{i}.example/rss", ok=True, status=200, entries=2, kept=2, ms=30) for i, s in enumerate(sources)],
        feeds_ok=len(sources),
        feeds_total=len(sources),
    )


DIRECTORY = {
    "LMT": TickerMatch(ticker="LMT", name="LOCKHEED MARTIN CORP", exchange="NYSE", cik=936468),
    "RTX": TickerMatch(ticker="RTX", name="RTX Corp", exchange="NYSE", cik=101829),
    "KTOS": TickerMatch(ticker="KTOS", name="KRATOS DEFENSE & SECURITY SOLUTIONS, INC.", exchange="Nasdaq", cik=1069258),
    "AVAV": TickerMatch(ticker="AVAV", name="AeroVironment Inc", exchange="Nasdaq", cik=1368622),
    "MRCY": TickerMatch(ticker="MRCY", name="MERCURY SYSTEMS INC", exchange="Nasdaq", cik=1049521),
    "HWM": TickerMatch(ticker="HWM", name="Howmet Aerospace Inc.", exchange="NYSE", cik=4281),
    "DAL": TickerMatch(ticker="DAL", name="Delta Air Lines, Inc.", exchange="NYSE", cik=27904),
    "SPY": TickerMatch(ticker="SPY", name="SPDR S&P 500 ETF TRUST", exchange="NYSE", cik=884394),
    "GLD": TickerMatch(ticker="GLD", name="SPDR GOLD TRUST", exchange="NYSE", cik=1222333),
    "SHEL": TickerMatch(ticker="SHEL", name="Shell plc", exchange="NYSE", cik=1306965),
    "TDW": TickerMatch(ticker="TDW", name="TIDEWATER INC", exchange="NYSE", cik=98222),
    "OII": TickerMatch(ticker="OII", name="OCEANEERING INTERNATIONAL INC", exchange="NYSE", cik=73756),
    "HAL": TickerMatch(ticker="HAL", name="HALLIBURTON CO", exchange="NYSE", cik=45012),
    "FTI": TickerMatch(ticker="FTI", name="TechnipFMC plc", exchange="NYSE", cik=1681459),
    "NFE": TickerMatch(ticker="NFE", name="New Fortress Energy Inc.", exchange="Nasdaq", cik=1749723),
    "XOM": TickerMatch(ticker="XOM", name="EXXON MOBIL CORP", exchange="NYSE", cik=34088),
}
PRICES = {"LMT": 450.0, "RTX": 120.0, "KTOS": 30.0, "AVAV": 200.0, "MRCY": 45.0, "HWM": 150.0, "DAL": 55.0, "SPY": 640.0}
CAPS = {"LMT": 110e9, "RTX": 150e9, "KTOS": 5e9, "AVAV": 8e9, "MRCY": 3e9, "HWM": 60e9, "DAL": 40e9, "SPY": 600e9}
calls: dict[str, list] = {"quotes": [], "google_news": [], "history": [], "profile": []}


def fake_lookup(symbol: str) -> TickerMatch | None:
    key = tickers.normalize_symbol(symbol)
    return DIRECTORY.get(key) if key else None


def fake_search(query: str, limit: int = 8) -> list[TickerMatch]:
    prefix = tickers.normalize_symbol(query)
    needle = (query or "").strip().lower()
    if not prefix or limit <= 0:
        return []
    us = [m for m in DIRECTORY.values() if m.exchange in tickers.US_EXCHANGES]
    by_ticker = sorted((m for m in us if m.ticker.startswith(prefix)), key=lambda m: (len(m.ticker), m.ticker))
    seen = {m.ticker for m in by_ticker}
    by_name = sorted((m for m in us if m.ticker not in seen and needle in m.name.lower()), key=lambda m: (len(m.name), m.name))
    return (by_ticker + by_name)[:limit]


def fake_quote(symbol: str) -> Quote | None:
    if symbol not in PRICES:
        return None
    price = PRICES[symbol]
    return Quote(symbol=symbol, price=price, previous_close=round(price / 1.02, 2), change_pct=2.0, currency="USD", market_cap=CAPS.get(symbol), exchange="NYQ", as_of=_iso(NOW))


async def fake_aget_quotes(symbols):
    calls["quotes"].append(list(symbols))
    return {s: fake_quote(s) for s in symbols}


async def fake_aget_profile(symbol: str):
    calls["profile"].append(symbol)
    return Profile(symbol=symbol, name=DIRECTORY[symbol].name if symbol in DIRECTORY else symbol, sector="Industrials", industry="Aerospace & Defense", market_cap=CAPS.get(symbol), avg_volume=1.2e6)


HISTORY = {
    "LMT": dict(ret_1w=2.0, ret_1m=15.0, ret_3m=20.0, ret_6m=25.0, volume_ratio_10d_vs_6m=1.4),
    "SPY": dict(ret_1w=0.5, ret_1m=3.0, ret_3m=6.0, ret_6m=9.0, volume_ratio_10d_vs_6m=1.0),
}


def fake_get_history_batch(symbols, period: str = "6mo"):
    calls["history"].append((list(symbols), period))
    return {s: (History(symbol=s, as_of=_iso(NOW)[:10], **HISTORY[s]) if s in HISTORY else None) for s in symbols}


async def fake_aget_history_batch(symbols, period: str = "6mo"):
    return fake_get_history_batch(symbols, period)


async def fake_google_news(query: str, days: int = 30, limit: int = 15) -> list[Headline]:
    calls["google_news"].append((query, days, limit))
    n = len(calls["google_news"])
    return [
        Headline(id=f"G{i}", title=f"Lockheed Martin interceptor production award coverage {n}-{i}", source="Reuters", published=_iso(NOW - timedelta(days=i + n)), url=f"https://g.example/{n}/{i}")
        for i in range(1, 4)
    ]


# --------------------------------------------------------------------------- fixtures


def _rebind_database(mp: pytest.MonkeyPatch) -> None:
    """Point every module-level engine reference at the temp SQLite file (only needed if api was imported first)."""
    if database.DATABASE_URL == DB_URL:
        return
    engine = create_engine(DB_URL, connect_args={"check_same_thread": False})
    mp.setattr(database, "DATABASE_URL", DB_URL)
    mp.setattr(database, "IS_SQLITE", True)
    mp.setattr(database, "engine", engine)
    for module in (catalysts_router, research_router, health_router):
        mp.setattr(module, "engine", engine)


def _force_mock(mp: pytest.MonkeyPatch) -> None:
    if settings.llm_mock and not settings.api_token:
        return
    mocked = replace(settings, llm_mock=True, api_token="")
    for module in (llm, health_router):
        mp.setattr(module, "settings", mocked)
    import api.main as main_module

    mp.setattr(main_module, "settings", mocked)


@pytest.fixture(scope="module")
def client():
    mp = pytest.MonkeyPatch()
    _rebind_database(mp)
    _force_mock(mp)
    world = build_world_context()

    async def fake_get_world_context(hours: int = 72, max_age_s: float = 600) -> WorldContext:
        return world

    mp.setattr(news, "get_world_context", fake_get_world_context)
    mp.setattr(news, "google_news", fake_google_news)
    mp.setattr(market, "aget_quotes", fake_aget_quotes)
    mp.setattr(market, "aget_profile", fake_aget_profile)
    mp.setattr(market, "get_history_batch", fake_get_history_batch, raising=False)
    mp.setattr(market, "aget_history_batch", fake_aget_history_batch, raising=False)
    mp.setattr(market, "return_since", lambda history, date_iso: None, raising=False)
    mp.setattr(tickers, "lookup", fake_lookup)
    mp.setattr(tickers, "search", fake_search)
    mp.setattr(tickers, "ensure_loaded", lambda force=False: True)
    mp.setattr(tickers, "load_snapshot", lambda: True, raising=False)

    with TestClient(app) as c:
        yield c

    try:
        database.engine.dispose()  # while patched, so the rebound engine (if any) releases the file
    finally:
        mp.undo()
        shutil.rmtree(TMP_DIR, ignore_errors=True)


def poll(client: TestClient, job_id: str, timeout: float = 30.0) -> dict:
    deadline = time.monotonic() + timeout
    while True:
        r = client.get(f"/jobs/{job_id}")
        assert r.status_code == 200, r.text
        job = r.json()
        if job["status"] in ("done", "error"):
            return job
        if time.monotonic() > deadline:
            pytest.fail(f"job {job_id} did not finish within {timeout}s: {job}")
        time.sleep(0.05)


def finished(client: TestClient, job_id: str) -> dict:
    job = poll(client, job_id)
    assert job["status"] == "done", f"job failed at {job['failed_step']!r}: {job['error']}"
    assert all(step["status"] == "done" and isinstance(step["seconds"], (int, float)) for step in job["steps"]), job["steps"]
    return job


# --------------------------------------------------------------------------- health / jobs


def test_health_reports_version_mock_model_and_db(client):
    r = client.get("/health")
    assert r.status_code == 200
    body = r.json()
    assert body["status"] == "ok"
    assert body["version"] == settings.version and body["version"]
    assert body["model"] == "mock"
    assert body["llm_mock"] is True and body["llm_configured"] is True
    assert body["auth_required"] is False
    assert body["db"]["ok"] is True and body["db"]["driver"] == "sqlite" and body["db"]["item_count"] == 0
    assert set(body["sec_tickers"]) >= {"count", "loaded_from"}
    assert set(body["market"]) >= {"ok"}
    assert body["jobs"]["max_per_day"] > 0
    assert isinstance(body["uptime_s"], int)


def test_unknown_job_is_404(client):
    r = client.get("/jobs/unknown")
    assert r.status_code == 404
    assert "restarted" in r.json()["detail"]


def test_world_context_diagnostics(client):
    r = client.get("/catalysts/world-context", params={"refresh": "true"})
    assert r.status_code == 200
    assert r.json()["headline_count"] == 10


# --------------------------------------------------------------------------- generate


def test_generate_returns_job_and_dedupes_while_running(client):
    r = client.post("/catalysts/generate", json={})
    assert r.status_code == 200, r.text
    accepted = r.json()
    assert accepted["kind"] == "generate" and accepted["reused"] is False and accepted["job_id"]

    again = client.post("/catalysts/generate", json={"focus": ""})
    assert again.status_code == 200
    assert again.json() == {"job_id": accepted["job_id"], "kind": "generate", "reused": True}

    job = finished(client, accepted["job_id"])
    assert [s["key"] for s in job["steps"]] == ["context", "predict", "validate", "save"]
    assert job["steps"][0]["detail"].startswith("10 headlines from")
    run = job["result"]
    assert isinstance(run["id"], int) and run["model"] == "mock" and run["focus"] is None
    assert run["context"]["headline_count"] == 10 and run["context"]["headlines_in_prompt"] == 10
    state["run"] = run


def test_generated_run_has_four_validated_predictions(client):
    run = state["run"]
    predictions, dropped = run["predictions"], run["dropped"]
    # The mock fixture returns 4 drafts. Today every one of them fails strict validation (its headline
    # citations are shifted by one, see test_catalysts_validation.test_mock_fixture_cites_context_ids_in_prompt_order),
    # so the engine keeps all 4 leniently with the failures recorded as validation notes.
    assert len(predictions) + len(dropped) == 4
    assert len(predictions) >= 2
    titles = [p["title"] for p in predictions]
    assert "FOMC holds rates at the October meeting" in titles
    assert "Pentagon awards a second multi-year interceptor production agreement" in titles
    for p in predictions:
        assert len(p["id"]) == 8
        assert isinstance(p["sources"], list)
        assert all(s["url"].startswith("https://news.example/") for s in p["sources"])
        assert isinstance(p["validation_notes"], list)
        assert p["probability"]["estimate_pct"] == p["probability"]["base_rate_pct"] + sum(a["points"] for a in p["probability"]["adjustments"])
        assert p["beneficiaries"] is None
        assert p["headline_overlap"] is not None
    if dropped:
        assert all("fewer than 2" in reason for reason in dropped)


def test_generated_predictions_cite_resolved_sources(client):
    predictions = state["run"]["predictions"]
    assert predictions
    for p in predictions:
        assert p["sources"], p["title"]
        assert len(p["signals"]["confirmation"]) >= 2 and len(p["signals"]["invalidation"]) >= 2


def test_latest_and_run_lookup(client):
    run = state["run"]
    latest = client.get("/catalysts/latest")
    assert latest.status_code == 200
    assert latest.json()["id"] == run["id"]
    assert [p["id"] for p in latest.json()["predictions"]] == [p["id"] for p in run["predictions"]]

    by_id = client.get(f"/catalysts/runs/{run['id']}")
    assert by_id.status_code == 200 and by_id.json()["id"] == run["id"]
    assert client.get("/catalysts/runs/999999").status_code == 404


# --------------------------------------------------------------------------- beneficiaries


def _prediction(title_prefix: str) -> dict:
    return next(p for p in state["run"]["predictions"] if p["title"].startswith(title_prefix))


def test_beneficiaries_for_defense_prediction(client):
    run_id = state["run"]["id"]
    pred = _prediction("Pentagon")
    r = client.post(f"/catalysts/runs/{run_id}/predictions/{pred['id']}/beneficiaries")
    assert r.status_code == 200, r.text
    assert r.json()["kind"] == "beneficiaries"

    job = finished(client, r.json()["job_id"])
    assert [s["key"] for s in job["steps"]] == ["candidates", "validate_tickers", "quotes", "save"]
    result = job["result"]
    assert result["run_id"] == run_id and result["prediction_id"] == pred["id"]
    bene = result["beneficiaries"]
    tickers_out = [c["ticker"] for c in bene["companies"]]
    assert {"LMT", "RTX", "KTOS"} <= set(tickers_out)
    assert "SPY" not in tickers_out
    assert {(c["ticker"], c["reason"]) for c in bene["rejected"]} == {
        ("SPY", "fund or trust, not an operating company"),
        ("RHM", "not found on NYSE or Nasdaq"),
    }
    directions = [c["direction"] for c in bene["companies"]]
    assert directions == sorted(directions, key=lambda d: d != "benefits")
    lmt = next(c for c in bene["companies"] if c["ticker"] == "LMT")
    assert lmt["quote"]["price"] == 450.0 and lmt["exchange"] == "NYSE" and lmt["company_name"] == "Lockheed Martin Corp"
    assert bene["model"] == "mock" and bene["note"] is None

    # persisted on the run
    stored = client.get(f"/catalysts/runs/{run_id}").json()
    stored_pred = next(p for p in stored["predictions"] if p["id"] == pred["id"])
    assert [c["ticker"] for c in stored_pred["beneficiaries"]["companies"]] == tickers_out
    state["pred"] = stored_pred
    state["company"] = lmt


def test_beneficiaries_for_macro_prediction_rejects_gld(client):
    run_id = state["run"]["id"]
    pred = _prediction("FOMC")
    r = client.post(f"/catalysts/runs/{run_id}/predictions/{pred['id']}/beneficiaries")
    assert r.status_code == 200, r.text
    bene = finished(client, r.json()["job_id"])["result"]["beneficiaries"]
    assert ("GLD", "fund or trust, not an operating company") in {(c["ticker"], c["reason"]) for c in bene["rejected"]}
    assert "GLD" not in [c["ticker"] for c in bene["companies"]]
    assert {"SHEL", "TDW", "OII", "HAL", "FTI", "NFE", "XOM"} == {c["ticker"] for c in bene["companies"]}


def test_beneficiaries_unknown_prediction_or_run_is_404(client):
    run_id = state["run"]["id"]
    assert client.post(f"/catalysts/runs/{run_id}/predictions/nope/beneficiaries").status_code == 404
    assert client.post("/catalysts/runs/999999/predictions/nope/beneficiaries").status_code == 404


# --------------------------------------------------------------------------- watchlist


def _watchlist_body() -> dict:
    pred, company = state["pred"], state["company"]
    return {
        "ticker": "lmt",
        "company_name": company["company_name"],
        "catalyst_title": pred["title"],
        "probability_pct": pred["probability"]["estimate_pct"],
        "resolution_deadline": pred["resolution_deadline"],
        "snapshot": {"prediction": pred, "company": company},
        "price_at_add": company["quote"]["price"],
    }


def test_watchlist_create_is_idempotent(client):
    body = _watchlist_body()
    r = client.post("/watchlist", json=body)
    assert r.status_code == 201, r.text
    item = r.json()
    assert item["ticker"] == "LMT" and item["status"] == "watching"
    assert item["catalyst_title"] == state["pred"]["title"]
    assert item["probability_pct"] == 40 and item["last_price"] == 450.0
    assert item["snapshot"]["company"]["ticker"] == "LMT"
    assert "beneficiaries" not in item["snapshot"]["prediction"] or item["snapshot"]["prediction"]["beneficiaries"] is None
    assert item["research"] is None and item["research_at"] is None
    assert item["created_at"].endswith("Z") or "+00:00" in item["created_at"]

    again = client.post("/watchlist", json=body)
    assert again.status_code == 200
    assert again.json()["id"] == item["id"]
    state["item_id"] = item["id"]


def test_watchlist_create_validation(client):
    assert client.post("/watchlist", json={"ticker": "  ", "catalyst_title": "x"}).status_code == 422
    assert client.post("/watchlist", json={"ticker": "LMT", "catalyst_title": "x", "probability_pct": 0}).status_code == 422


def test_watchlist_list_attaches_quotes(client):
    r = client.get("/watchlist")
    assert r.status_code == 200
    items = r.json()
    assert [i["id"] for i in items] == [state["item_id"]]
    item = items[0]
    assert item["quote"]["symbol"] == "LMT" and item["quote"]["price"] == 450.0
    assert item["last_price"] == 450.0 and item["last_quote_at"]
    assert calls["quotes"][-1] == ["LMT"]

    no_quotes = client.get("/watchlist", params={"quotes": "false"}).json()
    assert no_quotes[0]["quote"] is None

    assert client.get("/watchlist", params={"q": "lockheed"}).json()[0]["id"] == state["item_id"]
    assert client.get("/watchlist", params={"q": "zzz"}).json() == []
    assert client.get("/watchlist", params={"status": "confirmed"}).json() == []
    assert client.get("/watchlist", params={"status": "bogus"}).status_code == 422


def test_watchlist_get_and_patch(client):
    item_id = state["item_id"]
    r = client.get(f"/watchlist/{item_id}")
    assert r.status_code == 200 and r.json()["quote"]["price"] == 450.0

    r = client.patch(f"/watchlist/{item_id}", json={"status": "confirmed", "notes": "award language in NDAA"})
    assert r.status_code == 200, r.text
    assert r.json()["status"] == "confirmed" and r.json()["notes"] == "award language in NDAA"
    assert r.json()["updated_at"] >= r.json()["created_at"]

    assert client.patch(f"/watchlist/{item_id}", json={"status": "bogus"}).status_code == 422
    assert client.patch(f"/watchlist/{item_id}", json={"probability_pct": 55}).json()["probability_pct"] == 55
    assert client.get("/watchlist", params={"status": "confirmed"}).json()[0]["id"] == item_id
    assert client.patch("/watchlist/999999", json={"notes": "x"}).status_code == 404


# --------------------------------------------------------------------------- research


def test_research_produces_a_report_on_the_item(client):
    item_id = state["item_id"]
    r = client.post(f"/research/{item_id}")
    assert r.status_code == 200, r.text
    assert r.json()["kind"] == "research"

    job = finished(client, r.json()["job_id"])
    assert [s["key"] for s in job["steps"]] == ["market", "evidence", "analyze", "check", "save"]
    assert job["steps"][0]["detail"] == "quote available"
    report = job["result"]
    assert report["watchlist_id"] == item_id and report["ticker"] == "LMT"
    assert report["summary"]
    assert report["catalyst_probability"] == {"carried_pct": 40, "revised_pct": 40, "revision_reason": ""}
    assert report["company_capture"]["probability_pct"] == 70
    assert report["joint_probability_pct"] == 28  # round(40 * 70 / 100)
    assert report["priced_in"]["verdict"] in ("low", "partial", "high")
    assert report["priced_in"]["verdict"] == "partial" == report["priced_in_prior"]  # +12% vs SPY over 1m -> partial
    assert report["snapshot"]["price"] == 450.0 and report["snapshot"]["rel_1m_vs_spy"] == 12.0
    assert report["snapshot"]["sector"] == "Industrials" and report["snapshot"]["quote_available"] is True
    assert report["sources"] and report["sources"][0]["id"] == "E1"
    assert report["news_volume"]["total"] > 0
    assert report["what_must_happen"][0]["status"] == "done" and report["what_must_happen"][0]["evidence_ids"] == ["E1"]
    assert len(report["signals"]["confirmation"]) >= 1 and len(report["signals"]["invalidation"]) >= 1
    assert report["model"] == "mock"
    assert len(calls["google_news"]) >= 3 and any("Lockheed Martin" in q for q, _, _ in calls["google_news"])

    item = client.get(f"/watchlist/{item_id}").json()
    assert item["research"]["summary"] == report["summary"]
    assert item["research"]["joint_probability_pct"] == 28
    assert item["research"]["priced_in"]["verdict"] == "partial"
    assert item["research_at"] is not None
    assert item["probability_pct"] == 55  # unchanged: revised == carried


def test_research_unknown_item_is_404(client):
    assert client.post("/research/999999").status_code == 404


# --------------------------------------------------------------------------- export / delete


def test_export_contains_the_item(client):
    r = client.get("/watchlist/export")
    assert r.status_code == 200
    body = r.json()
    assert body["exported_at"]
    ids = [i["id"] for i in body["items"]]
    assert ids == [state["item_id"]]
    exported = body["items"][0]
    assert exported["ticker"] == "LMT" and exported["status"] == "confirmed"
    assert exported["research_json"] and exported["research_at"]
    state["export"] = body


def test_import_skips_existing_rows(client):
    r = client.post("/watchlist/import", json=state["export"])
    assert r.status_code == 201 and r.json() == {"added": 0}


def test_delete_removes_the_item(client):
    item_id = state["item_id"]
    assert client.delete(f"/watchlist/{item_id}").status_code == 204
    assert client.get(f"/watchlist/{item_id}").status_code == 404
    assert client.delete(f"/watchlist/{item_id}").status_code == 404
    assert client.get("/watchlist").json() == []
    assert client.get("/health").json()["db"]["item_count"] == 0


def test_import_restores_deleted_rows(client):
    r = client.post("/watchlist/import", json=state["export"])
    assert r.status_code == 201 and r.json() == {"added": 1}
    items = client.get("/watchlist", params={"status": "all", "quotes": "false"}).json()
    assert len(items) == 1 and items[0]["ticker"] == "LMT" and items[0]["research"]["joint_probability_pct"] == 28
