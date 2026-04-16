"""Deep research service - orchestrates LLM for per-ticker research."""

from api.prompts.research import RESEARCH_SYSTEM, build_research_user_message
from api.services.guardrails import sanitize_research_output
from api.services.llm_client import chat


async def run_research(
    ticker: str,
    catalyst_context: str,
    hypothesis: str = "",
    sources: list[str] | None = None,
    theme_title: str = "",
    theme_headlines: list[str] | None = None,
) -> str:
    """
    Run deep research on a ticker with catalyst context.
    Returns markdown report. Applies guardrails for research-only compliance.
    """
    user_msg = build_research_user_message(
        ticker=ticker,
        catalyst_context=catalyst_context,
        hypothesis=hypothesis,
        sources=sources or [],
        theme_title=theme_title,
        theme_headlines=theme_headlines or [],
    )
    messages = [
        {"role": "system", "content": RESEARCH_SYSTEM},
        {"role": "user", "content": user_msg},
    ]
    report = await chat(messages)
    return sanitize_research_output(report)
