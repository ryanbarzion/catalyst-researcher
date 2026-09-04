import json
from datetime import datetime, timezone
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Query, Response
from sqlmodel import Session, or_, select

from api.core.database import get_session
from api.models.watchlist import STATUSES, WatchlistItem
from api.schemas.watchlist import WatchlistCreate, WatchlistExport, WatchlistOut, WatchlistUpdate
from api.services import market, tickers

router = APIRouter(prefix="/watchlist", tags=["watchlist"])


def _now() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None)


def _out(rows: list[WatchlistItem], quotes: dict) -> list[WatchlistOut]:
    return [WatchlistOut.from_row(row, quotes.get(row.ticker)) for row in rows]


@router.get("", response_model=list[WatchlistOut])
async def list_items(
    session: Session = Depends(get_session),
    status: str | None = Query(default=None, description="watching | confirmed | invalidated | archived | all"),
    q: str | None = Query(default=None, description="text filter on ticker, company, catalyst"),
    quotes: bool = Query(default=True, description="attach delayed quotes"),
) -> list[WatchlistOut]:
    stmt = select(WatchlistItem)
    if status and status != "all":
        if status not in STATUSES:
            raise HTTPException(status_code=422, detail=f"status must be one of {', '.join(STATUSES)} or all")
        stmt = stmt.where(WatchlistItem.status == status)
    elif not status:
        stmt = stmt.where(WatchlistItem.status != "archived")
    if q and q.strip():
        needle = f"%{q.strip()}%"
        stmt = stmt.where(
            or_(
                WatchlistItem.ticker.ilike(needle),
                WatchlistItem.company_name.ilike(needle),
                WatchlistItem.catalyst_title.ilike(needle),
            )
        )
    rows = session.exec(stmt.order_by(WatchlistItem.updated_at.desc())).all()
    quote_map: dict = {}
    if quotes and rows:
        symbols = sorted({row.ticker for row in rows if row.status != "archived"})
        if symbols:
            quote_map = await market.aget_quotes(symbols)
            changed = False
            for row in rows:
                quote = quote_map.get(row.ticker)
                if quote and quote.price is not None:
                    row.last_price, row.last_change_pct, row.last_quote_at = quote.price, quote.change_pct, quote.as_of
                    session.add(row)
                    changed = True
            if changed:
                session.commit()
    return _out(rows, quote_map)


@router.get("/export", response_model=WatchlistExport)
def export_items(session: Session = Depends(get_session)) -> WatchlistExport:
    rows = session.exec(select(WatchlistItem).order_by(WatchlistItem.id)).all()
    items = []
    for row in rows:
        data = row.model_dump()
        for key in ("created_at", "updated_at", "research_at"):
            if isinstance(data.get(key), datetime):
                data[key] = data[key].isoformat()
        items.append(data)
    return WatchlistExport(exported_at=datetime.now(timezone.utc).isoformat(timespec="seconds"), items=items)


@router.post("/import", status_code=201)
def import_items(body: WatchlistExport, session: Session = Depends(get_session)) -> dict[str, int]:
    """Restore rows from an export. Existing rows with the same ticker + catalyst are skipped."""
    existing = {(r.ticker, r.catalyst_title) for r in session.exec(select(WatchlistItem)).all()}
    added = 0
    for data in body.items:
        ticker = str(data.get("ticker") or "").upper()
        title = str(data.get("catalyst_title") or "")
        if not ticker or not title or (ticker, title) in existing:
            continue
        row = WatchlistItem(
            status=data.get("status") if data.get("status") in STATUSES else "watching",
            ticker=ticker,
            company_name=str(data.get("company_name") or ""),
            catalyst_title=title,
            probability_pct=data.get("probability_pct"),
            resolution_deadline=data.get("resolution_deadline"),
            notes=str(data.get("notes") or ""),
            snapshot_json=data.get("snapshot_json") or "{}",
            research_json=data.get("research_json"),
            last_price=data.get("last_price"),
            last_change_pct=data.get("last_change_pct"),
            last_quote_at=data.get("last_quote_at"),
        )
        for key in ("created_at", "updated_at", "research_at"):
            value = data.get(key)
            if isinstance(value, str):
                try:
                    setattr(row, key, datetime.fromisoformat(value))
                except ValueError:
                    pass
        session.add(row)
        existing.add((ticker, title))
        added += 1
    session.commit()
    return {"added": added}


@router.post("", response_model=WatchlistOut)
def create_item(body: WatchlistCreate, response: Response, session: Session = Depends(get_session)) -> WatchlistOut:
    """Idempotent on ticker + catalyst title: returns the existing row instead of duplicating it."""
    title = body.catalyst_title.strip() or "Untitled catalyst"
    existing = session.exec(
        select(WatchlistItem).where(WatchlistItem.ticker == body.ticker, WatchlistItem.catalyst_title == title)
    ).first()
    if existing is not None:
        if existing.status == "archived":
            existing.status = "watching"
            existing.updated_at = _now()
            session.add(existing)
            session.commit()
            session.refresh(existing)
        response.status_code = 200
        return WatchlistOut.from_row(existing)

    match = tickers.lookup(body.ticker)
    snapshot: dict[str, Any] = dict(body.snapshot or {})
    if "prediction" in snapshot and isinstance(snapshot["prediction"], dict):
        snapshot["prediction"].pop("beneficiaries", None)
    row = WatchlistItem(
        ticker=body.ticker,
        company_name=body.company_name or (match.name if match else ""),
        catalyst_title=title,
        probability_pct=body.probability_pct,
        resolution_deadline=body.resolution_deadline,
        snapshot_json=json.dumps(snapshot),
        last_price=body.price_at_add,
    )
    session.add(row)
    session.commit()
    session.refresh(row)
    response.status_code = 201
    return WatchlistOut.from_row(row)


@router.get("/{item_id}", response_model=WatchlistOut)
async def get_item(item_id: int, session: Session = Depends(get_session)) -> WatchlistOut:
    row = session.get(WatchlistItem, item_id)
    if row is None:
        raise HTTPException(status_code=404, detail="Watchlist item not found")
    quotes = await market.aget_quotes([row.ticker])
    return WatchlistOut.from_row(row, quotes.get(row.ticker))


@router.patch("/{item_id}", response_model=WatchlistOut)
def update_item(item_id: int, body: WatchlistUpdate, session: Session = Depends(get_session)) -> WatchlistOut:
    row = session.get(WatchlistItem, item_id)
    if row is None:
        raise HTTPException(status_code=404, detail="Watchlist item not found")
    for key, value in body.model_dump(exclude_unset=True).items():
        setattr(row, key, value)
    row.updated_at = _now()
    session.add(row)
    session.commit()
    session.refresh(row)
    return WatchlistOut.from_row(row)


@router.delete("/{item_id}", status_code=204)
def delete_item(item_id: int, session: Session = Depends(get_session)) -> None:
    row = session.get(WatchlistItem, item_id)
    if row is None:
        raise HTTPException(status_code=404, detail="Watchlist item not found")
    session.delete(row)
    session.commit()
