"""Future Catalysts Probability router."""

from fastapi import APIRouter, HTTPException

from api.schemas.future_catalyst import (
    FutureCatalystsResponse,
    StocksForCatalystRequest,
    StocksForCatalystResponse,
)
from api.services.future_catalyst import (
    fetch_world_context,
    run_future_predictions,
    run_stocks_for_catalyst,
)

router = APIRouter(prefix="/future-catalysts", tags=["future-catalysts"])


@router.post("/generate", response_model=FutureCatalystsResponse)
async def post_generate():
    """Generate future catalyst predictions from world context."""
    try:
        world_context = fetch_world_context()
        predictions = await run_future_predictions(world_context=world_context)
        return FutureCatalystsResponse(
            predictions=predictions,
            world_context_summary=world_context[:500] + ("..." if len(world_context) > 500 else ""),
        )
    except ValueError as e:
        raise HTTPException(status_code=500, detail=str(e))
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Generate failed: {e}")


@router.post("/stocks-for-catalyst", response_model=StocksForCatalystResponse)
async def post_stocks_for_catalyst(body: StocksForCatalystRequest):
    """Generate stocks that would benefit from a given catalyst."""
    try:
        stocks = await run_stocks_for_catalyst(
            catalyst_title=body.catalyst_title,
            catalyst_description=body.catalyst_description,
            probability_reasoning=body.probability_reasoning,
        )
        return StocksForCatalystResponse(stocks=stocks)
    except ValueError as e:
        raise HTTPException(status_code=500, detail=str(e))
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Stocks-for-catalyst failed: {e}")
