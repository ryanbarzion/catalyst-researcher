import time

from fastapi import APIRouter
from sqlalchemy import text
from sqlmodel import Session, func, select

from api.core.config import settings
from api.core.database import engine, storage_description
from api.core.jobs import job_store
from api.models.watchlist import WatchlistItem
from api.services import market, tickers
from api.services.llm import active_model

router = APIRouter(tags=["health"])
_started = time.monotonic()


@router.get("/health")
def health() -> dict:
    db = storage_description()
    try:
        with engine.connect() as conn:
            conn.execute(text("SELECT 1"))
        with Session(engine) as session:
            db["item_count"] = int(session.exec(select(func.count()).select_from(WatchlistItem)).one())
        db["ok"] = True
    except Exception as exc:  # noqa: BLE001
        db["ok"] = False
        db["error"] = str(exc)[:200]
    return {
        "status": "ok" if db["ok"] else "degraded",
        "version": settings.version,
        "model": active_model(),
        "model_configured": settings.model,
        "llm_configured": settings.llm_configured,
        "llm_mock": settings.llm_mock,
        "auth_required": bool(settings.api_token),
        "db": db,
        "sec_tickers": tickers.status(),
        "market": market.status(),
        "jobs": job_store.stats(),
        "uptime_s": int(time.monotonic() - _started),
    }
