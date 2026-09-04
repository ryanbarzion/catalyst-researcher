import json
from datetime import datetime, timezone

from fastapi import APIRouter, Body, Depends, HTTPException
from sqlmodel import Session, select

from api.core.database import engine, get_session
from api.core.jobs import DailyCapReached, Job, job_store
from api.models.watchlist import CatalystRunRow
from api.schemas.catalysts import CatalystRun, GenerateRequest, Prediction
from api.schemas.jobs import JobAccepted
from api.schemas.news import WorldContext
from api.services import catalysts, news
from api.services.llm import active_model

router = APIRouter(prefix="/catalysts", tags=["catalysts"])

KEEP_RUNS = 20


def _load_run(row: CatalystRunRow) -> CatalystRun:
    return CatalystRun.model_validate(json.loads(row.payload_json))


def _save_run(session: Session, row: CatalystRunRow, run: CatalystRun) -> None:
    row.payload_json = run.model_dump_json()
    session.add(row)
    session.commit()


@router.post("/generate", response_model=JobAccepted)
async def generate(body: GenerateRequest | None = Body(default=None)) -> JobAccepted:
    focus = (body.focus or "").strip() if body else ""

    async def work(job: Job) -> dict:
        predictions, context, focus_note, dropped = await catalysts.generate_predictions(job, focus or None)
        job.progress("save", "Saving the run")
        with Session(engine) as session:
            row = CatalystRunRow(focus=focus or None, model=active_model())
            session.add(row)
            session.commit()
            session.refresh(row)
            run = CatalystRun(
                id=row.id or 0,
                created_at=row.created_at.replace(tzinfo=timezone.utc).isoformat(timespec="seconds"),
                focus=focus or None,
                focus_note=focus_note,
                model=row.model,
                context=context,
                predictions=predictions,
                dropped=dropped,
            )
            _save_run(session, row, run)
            _prune(session)
        return run.model_dump()

    try:
        job, reused = job_store.submit("generate", work, key=focus)
    except DailyCapReached as exc:
        raise HTTPException(status_code=429, detail=str(exc)) from exc
    return JobAccepted(job_id=job.id, kind=job.kind, reused=reused)


@router.get("/latest", response_model=CatalystRun | None)
def latest(session: Session = Depends(get_session)) -> CatalystRun | None:
    row = session.exec(select(CatalystRunRow).order_by(CatalystRunRow.id.desc())).first()
    return _load_run(row) if row else None


@router.get("/runs/{run_id}", response_model=CatalystRun)
def get_run(run_id: int, session: Session = Depends(get_session)) -> CatalystRun:
    row = session.get(CatalystRunRow, run_id)
    if row is None:
        raise HTTPException(status_code=404, detail="Run not found")
    return _load_run(row)


@router.post("/runs/{run_id}/predictions/{prediction_id}/beneficiaries", response_model=JobAccepted)
async def beneficiaries(run_id: int, prediction_id: str) -> JobAccepted:
    with Session(engine) as session:
        row = session.get(CatalystRunRow, run_id)
        if row is None:
            raise HTTPException(status_code=404, detail="Run not found")
        run = _load_run(row)
    prediction = next((p for p in run.predictions if p.id == prediction_id), None)
    if prediction is None:
        raise HTTPException(status_code=404, detail="Prediction not found in this run")

    async def work(job: Job) -> dict:
        result = await catalysts.find_beneficiaries(job, prediction)
        job.progress("save", "Saving")
        with Session(engine) as session:
            row2 = session.get(CatalystRunRow, run_id)
            if row2 is not None:
                run2 = _load_run(row2)
                for p in run2.predictions:
                    if p.id == prediction_id:
                        p.beneficiaries = result
                _save_run(session, row2, run2)
        return {"run_id": run_id, "prediction_id": prediction_id, "beneficiaries": result.model_dump()}

    try:
        job, reused = job_store.submit("beneficiaries", work, key=f"{run_id}:{prediction_id}")
    except DailyCapReached as exc:
        raise HTTPException(status_code=429, detail=str(exc)) from exc
    return JobAccepted(job_id=job.id, kind=job.kind, reused=reused)


@router.get("/world-context", response_model=WorldContext | None)
async def world_context(refresh: bool = False) -> WorldContext | None:
    """Diagnostics: the cached world context with per-feed results."""
    if refresh:
        return await news.get_world_context(hours=72, max_age_s=0)
    return news.cached_world_context()


def _prune(session: Session) -> None:
    rows = session.exec(select(CatalystRunRow).order_by(CatalystRunRow.id.desc())).all()
    for row in rows[KEEP_RUNS:]:
        session.delete(row)
    if len(rows) > KEEP_RUNS:
        session.commit()
