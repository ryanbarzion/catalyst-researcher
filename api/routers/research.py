import json
from datetime import datetime, timezone

from fastapi import APIRouter, Depends, HTTPException
from sqlmodel import Session

from api.core.database import engine
from api.core.jobs import DailyCapReached, Job, job_store
from api.core.owner import owner_id
from api.models.watchlist import WatchlistItem
from api.schemas.jobs import JobAccepted
from api.services import research

router = APIRouter(prefix="/research", tags=["research"])


@router.post("/{item_id}", response_model=JobAccepted)
async def run(item_id: int, owner: str = Depends(owner_id)) -> JobAccepted:
    with Session(engine) as session:
        row = session.get(WatchlistItem, item_id)
        if row is None or row.owner_id != owner:
            raise HTTPException(status_code=404, detail="Watchlist item not found")
        ticker, company_name = row.ticker, row.company_name
        try:
            snapshot = json.loads(row.snapshot_json or "{}")
        except ValueError:
            snapshot = {}

    async def work(job: Job) -> dict:
        report = await research.run_research(job, item_id, ticker, company_name, snapshot)
        job.progress("save", "Saving")
        with Session(engine) as session:
            row2 = session.get(WatchlistItem, item_id)
            if row2 is not None:
                row2.research_json = report.model_dump_json()
                row2.research_at = datetime.now(timezone.utc).replace(tzinfo=None)
                row2.updated_at = row2.research_at
                if report.catalyst_probability.revised_pct != report.catalyst_probability.carried_pct:
                    row2.probability_pct = report.catalyst_probability.revised_pct
                session.add(row2)
                session.commit()
        return report.model_dump()

    try:
        job, reused = job_store.submit("research", work, key=str(item_id))
    except DailyCapReached as exc:
        raise HTTPException(status_code=429, detail=str(exc)) from exc
    return JobAccepted(job_id=job.id, kind=job.kind, reused=reused)
