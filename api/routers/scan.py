from fastapi import APIRouter, Body, HTTPException

from api.schemas.scan import ScanResponse
from api.schemas.scan_request import ScanRequest
from api.services.scanner import run_scan

router = APIRouter(prefix="/scan", tags=["scan"])


@router.post("", response_model=ScanResponse)
async def post_scan(body: ScanRequest | None = Body(default=None)):
    """Run Catalyst Scanner; returns 5 ranked opportunities."""
    try:
        feeds = body.rss_feeds_override if (body and body.rss_feeds_override) else None
        result = await run_scan(rss_feeds_override=feeds)
        return ScanResponse(
            ideas=result.ideas,
            themes=result.themes,
            rss_items_fetched=result.rss_items_fetched,
            rss_sources_used=result.rss_sources_used,
            rss_errors=result.rss_errors,
            parse_ok=result.parse_ok,
            raw_output=result.raw_output,
            rss_headlines_preview=result.rss_headlines_preview,
        )
    except ValueError as e:
        raise HTTPException(status_code=500, detail=str(e))
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Scan failed: {e}")
