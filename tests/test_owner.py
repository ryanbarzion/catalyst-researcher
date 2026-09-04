"""Per-browser ownership of watchlist rows via the X-Owner header (offline, TestClient)."""

from __future__ import annotations

import os
import tempfile
from pathlib import Path

TMP_DIR = Path(tempfile.mkdtemp(prefix="catalyst-owner-test-"))
os.environ.setdefault("LLM_MOCK", "1")
os.environ.setdefault("DATABASE_URL", f"sqlite:///{(TMP_DIR / 'owner-test.db').as_posix()}")
os.environ.setdefault("API_TOKEN", "")

import pytest  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402
from sqlmodel import create_engine  # noqa: E402

from api.core import database  # noqa: E402
from api.core.owner import owner_id  # noqa: E402
from api.main import app  # noqa: E402
from api.routers import research as research_router  # noqa: E402
from api.services import market, tickers  # noqa: E402

A = {"X-Owner": "browser-aaaa-1111"}
B = {"X-Owner": "browser-bbbb-2222"}


@pytest.fixture(scope="module")
def client(module_monkeypatch=None):
    """TestClient on an isolated SQLite file with market/ticker network calls stubbed."""
    engine = create_engine(f"sqlite:///{(TMP_DIR / 'owner-test-2.db').as_posix()}", connect_args={"check_same_thread": False})
    mp = pytest.MonkeyPatch()
    mp.setattr(database, "engine", engine)
    from api.routers import catalysts as catalysts_router
    from api.routers import watchlist as watchlist_router  # noqa: F401 - uses get_session (patched below)

    mp.setattr(catalysts_router, "engine", engine, raising=False)
    mp.setattr(research_router, "engine", engine, raising=False)

    def get_session():
        from sqlmodel import Session

        with Session(engine) as session:
            yield session

    app.dependency_overrides[database.get_session] = get_session

    async def no_quotes(symbols):
        return {s: None for s in symbols}

    mp.setattr(market, "aget_quotes", no_quotes)
    mp.setattr(tickers, "lookup", lambda symbol: None)
    mp.setattr(tickers, "ensure_loaded", lambda force=False: True)
    mp.setattr(tickers, "load_snapshot", lambda: True, raising=False)
    with TestClient(app) as c:
        yield c
    app.dependency_overrides.clear()
    mp.undo()


def _item(ticker: str, title: str = "Brent above $100") -> dict:
    return {"ticker": ticker, "company_name": f"{ticker} Inc", "catalyst_title": title, "probability_pct": 60, "snapshot": {"prediction": {"title": title}, "company": {"ticker": ticker}}}


def test_owner_dependency_validates_header():
    assert owner_id("browser-aaaa-1111") == "browser-aaaa-1111"
    assert owner_id(None) == "public"
    assert owner_id("short") == "public"
    assert owner_id("has spaces in it") == "public"
    assert owner_id("x" * 65) == "public"


def test_lists_are_scoped_per_owner(client):
    a = client.post("/watchlist", json=_item("COP"), headers=A)
    assert a.status_code == 201
    b = client.post("/watchlist", json=_item("EOG"), headers=B)
    assert b.status_code == 201

    assert [i["ticker"] for i in client.get("/watchlist?status=all", headers=A).json()] == ["COP"]
    assert [i["ticker"] for i in client.get("/watchlist?status=all", headers=B).json()] == ["EOG"]
    assert client.get("/watchlist?status=all").json() == []  # no header -> the shared 'public' owner, empty here


def test_same_ticker_and_title_can_exist_for_two_owners(client):
    first = client.post("/watchlist", json=_item("XOM"), headers=A).json()
    second = client.post("/watchlist", json=_item("XOM"), headers=B).json()
    assert first["id"] != second["id"]
    again = client.post("/watchlist", json=_item("XOM"), headers=A)
    assert again.status_code == 200 and again.json()["id"] == first["id"]


def test_other_owner_cannot_read_update_delete_or_research(client):
    row = client.post("/watchlist", json=_item("DVN"), headers=A).json()
    assert client.get(f"/watchlist/{row['id']}", headers=B).status_code == 404
    assert client.patch(f"/watchlist/{row['id']}", json={"notes": "mine"}, headers=B).status_code == 404
    assert client.delete(f"/watchlist/{row['id']}", headers=B).status_code == 404
    assert client.post(f"/research/{row['id']}", headers=B).status_code == 404
    assert client.get(f"/watchlist/{row['id']}", headers=A).status_code == 200


def test_export_and_import_are_scoped(client):
    exported = client.get("/watchlist/export", headers=A).json()
    tickers_a = {i["ticker"] for i in exported["items"]}
    assert "COP" in tickers_a and "EOG" not in tickers_a

    before = {(i["ticker"], i["catalyst_title"]) for i in client.get("/watchlist?status=all", headers=B).json()}
    expected_new = [i for i in exported["items"] if (i["ticker"], i["catalyst_title"]) not in before]
    restored = client.post("/watchlist/import", json=exported, headers=B).json()
    assert restored["added"] == len(expected_new) and len(restored["ids"]) == restored["added"]
    assert {i["ticker"] for i in client.get("/watchlist?status=all", headers=B).json()} >= tickers_a
    # A's rows are untouched by B's import
    assert {i["ticker"] for i in client.get("/watchlist?status=all", headers=A).json()} == tickers_a


def test_claim_adopts_public_rows_once(client):
    C = {"X-Owner": "browser-cccc-3333"}
    # rows without a header belong to the shared 'public' owner (pre-upgrade data looks like this)
    assert client.post("/watchlist", json=_item("HAL", "Old row one")).status_code == 201
    assert client.post("/watchlist", json=_item("SLB", "Old row two")).status_code == 201
    assert client.post("/watchlist/claim").json() == {"claimed": 0}  # the public owner cannot claim
    assert client.post("/watchlist/claim", headers=A).json() == {"claimed": 0}  # A already owns rows
    assert client.post("/watchlist/claim", headers=C).json() == {"claimed": 2}
    assert {i["ticker"] for i in client.get("/watchlist?status=all", headers=C).json()} == {"HAL", "SLB"}
    assert client.get("/watchlist?status=all").json() == []
    assert client.post("/watchlist/claim", headers=C).json() == {"claimed": 0}  # nothing left, and C now owns rows


def test_import_accepts_browser_mirror_shape(client):
    payload = {
        "exported_at": "2026-09-04T00:00:00Z",
        "items": [
            {
                "ticker": "APA", "company_name": "APA Corp", "catalyst_title": "Brent above $100", "status": "confirmed",
                "probability_pct": 70, "notes": "kept in browser", "created_at": "2026-09-01T12:00:00Z",
                "snapshot": {"prediction": {"title": "Brent above $100"}, "company": {"ticker": "APA"}},
                "research": {"summary": "note"},
            }
        ],
    }
    res = client.post("/watchlist/import", json=payload, headers=A).json()
    assert res["added"] == 1
    row = client.get(f"/watchlist/{res['ids'][0]}", headers=A).json()
    assert row["status"] == "confirmed" and row["notes"] == "kept in browser"
    assert row["snapshot"]["company"]["ticker"] == "APA" and row["research"] == {"summary": "note"}
    assert row["created_at"].startswith("2026-09-01T12:00:00")
