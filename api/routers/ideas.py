from datetime import datetime

from fastapi import APIRouter, Depends, HTTPException, Query
from sqlmodel import Session, select

from api.core.database import get_session
from api.models.idea import Idea
from api.schemas.ideas import (
    ArchiveResponse,
    BulkArchiveRequest,
    IdeaCreate,
    IdeaManualCreate,
    IdeaPatch,
    IdeaResponse,
)

router = APIRouter(prefix="/ideas", tags=["ideas"])


@router.post("", response_model=IdeaResponse)
def post_ideas(body: IdeaCreate, session: Session = Depends(get_session)):
    """Create idea in DB."""
    idea = Idea(
        status=body.status,
        catalyst_theme=body.catalyst_theme,
        catalyst_summary=body.catalyst_summary,
        catalyst_window=body.catalyst_window,
        ticker=body.ticker,
        company=body.company,
        industry=body.industry,
        why_benefits=body.why_benefits,
        valuation_notes=body.valuation_notes,
        mispricing_notes=body.mispricing_notes,
        risks_invalidation=body.risks_invalidation,
        sources=body.sources,
        catalyst_prob=body.catalyst_prob,
        mispricing=body.mispricing,
        quality=body.quality,
        valuation=body.valuation,
        total=body.total,
        priced_in_score=body.priced_in_score,
        news_saturation_count=body.news_saturation_count,
        crowding_reasoning=body.crowding_reasoning,
        strategy_fit_score=body.strategy_fit_score,
        source_quality_score=body.source_quality_score,
        notes=body.notes,
        hypothesis=body.hypothesis,
        thesis_last_updated_at=body.thesis_last_updated_at,
        catalyst_window_start_date=body.catalyst_window_start_date,
        catalyst_window_end_date=body.catalyst_window_end_date,
        catalyst_status=body.catalyst_status,
        tags=body.tags,
        next_milestones=body.next_milestones,
        confirmation_signals=body.confirmation_signals,
        invalidation_signals=body.invalidation_signals,
        end_of_line_risk=body.end_of_line_risk,
        end_of_line_reason=body.end_of_line_reason,
    )
    session.add(idea)
    session.commit()
    session.refresh(idea)
    return IdeaResponse.model_validate(idea)


@router.get("", response_model=list[IdeaResponse])
def get_ideas(
    session: Session = Depends(get_session),
    status: str | None = Query(default=None),
    theme: str | None = Query(default=None),
    min_score: int | None = Query(default=None, ge=1, le=10),
    max_score: int | None = Query(default=None, ge=1, le=10),
    sort_by: str = Query(default="total"),
):
    """List ideas with optional filters. Sort by total (desc) by default."""
    stmt = select(Idea)
    if status:
        stmt = stmt.where(Idea.status == status)
    if theme:
        stmt = stmt.where(Idea.catalyst_theme.ilike(f"%{theme}%"))
    if min_score is not None:
        stmt = stmt.where(Idea.total >= min_score)
    if max_score is not None:
        stmt = stmt.where(Idea.total <= max_score)

    if sort_by == "total":
        stmt = stmt.order_by(Idea.total.desc())
    elif sort_by == "created_at":
        stmt = stmt.order_by(Idea.created_at.desc())
    elif sort_by == "ticker":
        stmt = stmt.order_by(Idea.ticker.asc())

    ideas = session.exec(stmt).all()
    return [IdeaResponse.model_validate(i) for i in ideas]


@router.post("/manual", response_model=IdeaResponse)
def post_manual_idea(body: IdeaManualCreate, session: Session = Depends(get_session)):
    """Create an idea with minimal required fields for manual workflow."""
    now = datetime.utcnow()
    idea = Idea(
        status=body.status,
        catalyst_theme=body.catalyst_theme,
        catalyst_summary=body.catalyst_summary or body.hypothesis[:160] or body.catalyst_theme,
        catalyst_window=body.catalyst_window or "next 1-3 months",
        ticker=body.ticker.upper().strip(),
        company=(body.company or body.ticker).strip(),
        industry="",
        why_benefits=body.hypothesis,
        valuation_notes="",
        mispricing_notes="",
        risks_invalidation="",
        sources="No sources available",
        catalyst_prob=5,
        mispricing=5,
        quality=5,
        valuation=5,
        total=5,
        hypothesis=body.hypothesis,
        thesis_last_updated_at=now,
        catalyst_window_start_date=body.catalyst_window_start_date,
        catalyst_window_end_date=body.catalyst_window_end_date,
        catalyst_status=body.catalyst_status or body.status,
        tags=body.tags,
    )
    session.add(idea)
    session.commit()
    session.refresh(idea)
    return IdeaResponse.model_validate(idea)


@router.get("/{idea_id}", response_model=IdeaResponse)
def get_idea(idea_id: int, session: Session = Depends(get_session)):
    """Get single idea by ID."""
    idea = session.get(Idea, idea_id)
    if not idea:
        raise HTTPException(status_code=404, detail="Idea not found")
    return IdeaResponse.model_validate(idea)


@router.patch("/{idea_id}", response_model=IdeaResponse)
def patch_idea(idea_id: int, body: IdeaPatch, session: Session = Depends(get_session)):
    """Patch selected mutable fields for an idea."""
    idea = session.get(Idea, idea_id)
    if not idea:
        raise HTTPException(status_code=404, detail="Idea not found")

    updates = body.model_dump(exclude_unset=True)
    if "hypothesis" in updates:
        updates["thesis_last_updated_at"] = datetime.utcnow()
    for key, value in updates.items():
        setattr(idea, key, value)

    session.add(idea)
    session.commit()
    session.refresh(idea)
    return IdeaResponse.model_validate(idea)


@router.delete("/{idea_id}", response_model=ArchiveResponse)
def archive_idea(idea_id: int, session: Session = Depends(get_session)):
    """Archive idea without deleting row (soft archive)."""
    idea = session.get(Idea, idea_id)
    if not idea:
        raise HTTPException(status_code=404, detail="Idea not found")

    idea.status = "Archived"
    session.add(idea)
    session.commit()
    return ArchiveResponse(ok=True, id=idea_id, status=idea.status)


@router.post("/bulk-archive", response_model=ArchiveResponse)
def bulk_archive_ideas(body: BulkArchiveRequest, session: Session = Depends(get_session)):
    """Archive multiple ideas in one request."""
    if not body.ids:
        return ArchiveResponse(ok=True, id=0, status="Archived")
    updated = 0
    for idea_id in body.ids:
        idea = session.get(Idea, idea_id)
        if not idea:
            continue
        idea.status = "Archived"
        session.add(idea)
        updated += 1
    session.commit()
    return ArchiveResponse(ok=updated > 0, id=updated, status="Archived")


@router.delete("/{idea_id}/permanent", response_model=ArchiveResponse)
def delete_idea_permanently(idea_id: int, session: Session = Depends(get_session)):
    """Permanently delete an idea row."""
    idea = session.get(Idea, idea_id)
    if not idea:
        raise HTTPException(status_code=404, detail="Idea not found")
    session.delete(idea)
    session.commit()
    return ArchiveResponse(ok=True, id=idea_id, status="Deleted")
