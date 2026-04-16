import json

from fastapi import APIRouter, Depends, HTTPException
from sqlmodel import Session

from api.core.database import get_session
from api.schemas.research import ResearchRequest, ResearchResponse
from api.services.research import run_research

router = APIRouter(prefix="/research", tags=["research"])


@router.post("", response_model=ResearchResponse)
async def post_research(body: ResearchRequest, session: Session = Depends(get_session)):
    """Deep research on ticker + catalyst context. Optionally saves to idea if idea_id provided."""
    try:
        hypothesis = (body.hypothesis or "").strip()
        sources = [str(s).strip() for s in body.sources if str(s).strip()]

        idea = None
        if body.idea_id is not None:
            from api.models.idea import Idea

            idea = session.get(Idea, body.idea_id)
            if idea:
                if not hypothesis:
                    hypothesis = (idea.hypothesis or "").strip()
                if not sources:
                    raw_sources = (idea.sources or "").strip()
                    if raw_sources:
                        try:
                            parsed = json.loads(raw_sources)
                            if isinstance(parsed, list):
                                sources = [str(s).strip() for s in parsed if str(s).strip()]
                        except json.JSONDecodeError:
                            if raw_sources.lower().startswith(("http://", "https://")):
                                sources = [raw_sources]

        report_md = await run_research(
            ticker=body.ticker,
            catalyst_context=body.catalyst_context,
            hypothesis=hypothesis,
            sources=sources,
            theme_title=body.theme_title,
            theme_headlines=body.theme_headlines,
        )
        if body.idea_id is not None:
            if idea:
                idea.report_md = report_md
                session.add(idea)
                session.commit()
        return ResearchResponse(report_md=report_md)
    except ValueError as e:
        raise HTTPException(status_code=500, detail=str(e))
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Research failed: {e}")
