"""Future Catalysts Probability service."""

from api.prompts.future_catalyst import (
    FUTURE_CATALYST_SYSTEM,
    STOCKS_FOR_CATALYST_SYSTEM,
    build_future_catalyst_user_message,
    build_stocks_for_catalyst_user_message,
)
from api.schemas.future_catalyst import (
    FutureCatalystPrediction,
    StockCandidate,
)
from api.services.llm_client import chat, extract_json_from_response
from api.services.rss import fetch_headlines, format_headlines_for_prompt


def fetch_world_context() -> str:
    """Fetch RSS headlines and return a condensed summary for grounding predictions."""
    result = fetch_headlines(max_per_feed=15)
    headlines = result.headlines[:80]
    if not headlines:
        return "No live headlines available. Use general knowledge of current economics, geopolitics, and macro trends."
    return format_headlines_for_prompt(headlines)


async def run_future_predictions(
    world_context: str,
    user_context: str = "",
) -> list[FutureCatalystPrediction]:
    """Generate future catalyst predictions from world context."""
    user_msg = build_future_catalyst_user_message(
        world_context=world_context,
        user_context=user_context,
    )
    messages = [
        {"role": "system", "content": FUTURE_CATALYST_SYSTEM},
        {"role": "user", "content": user_msg},
    ]
    response = await chat(messages)
    raw = extract_json_from_response(response)
    if not isinstance(raw, dict):
        raise ValueError("Expected JSON object with 'predictions' array")
    predictions_raw = raw.get("predictions", [])
    if not isinstance(predictions_raw, list):
        raise ValueError("Expected 'predictions' array")
    result: list[FutureCatalystPrediction] = []
    for item in predictions_raw[:5]:
        if not isinstance(item, dict):
            continue
        try:
            pred = FutureCatalystPrediction(
                catalyst_title=str(item.get("catalyst_title", "")).strip(),
                catalyst_description=str(item.get("catalyst_description", "")).strip(),
                probability_pct=max(1, min(99, int(item.get("probability_pct", 50)))),
                probability_reasoning=str(item.get("probability_reasoning", "")).strip(),
                time_horizon=str(item.get("time_horizon", "6-12 months")).strip(),
                confirmation_signals=[
                    str(s).strip() for s in item.get("confirmation_signals", [])
                    if isinstance(item.get("confirmation_signals"), list) and str(s).strip()
                ][:5],
                invalidation_signals=[
                    str(s).strip() for s in item.get("invalidation_signals", [])
                    if isinstance(item.get("invalidation_signals"), list) and str(s).strip()
                ][:5],
            )
            if pred.catalyst_title and pred.catalyst_description:
                result.append(pred)
        except (TypeError, ValueError):
            continue
    return result


async def run_stocks_for_catalyst(
    catalyst_title: str,
    catalyst_description: str,
    probability_reasoning: str,
) -> list[StockCandidate]:
    """Generate candidate stocks that would benefit from a given catalyst."""
    user_msg = build_stocks_for_catalyst_user_message(
        catalyst_title=catalyst_title,
        catalyst_description=catalyst_description,
        probability_reasoning=probability_reasoning,
    )
    messages = [
        {"role": "system", "content": STOCKS_FOR_CATALYST_SYSTEM},
        {"role": "user", "content": user_msg},
    ]
    response = await chat(messages)
    raw = extract_json_from_response(response)
    if not isinstance(raw, dict):
        raise ValueError("Expected JSON object with 'stocks' array")
    stocks_raw = raw.get("stocks", [])
    if not isinstance(stocks_raw, list):
        return []
    result: list[StockCandidate] = []
    for item in stocks_raw[:6]:
        if not isinstance(item, dict):
            continue
        symbol = str(item.get("symbol", "")).strip().upper()
        if not symbol:
            continue
        result.append(
            StockCandidate(
                symbol=symbol,
                rationale=str(item.get("rationale", "")).strip(),
                exposure=str(item.get("exposure", "")).strip(),
            )
        )
    return result
