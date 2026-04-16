"""Deep Research prompt."""

RESEARCH_SYSTEM = """You are a catalyst-driven investment research assistant. Your role is RESEARCH ONLY.
- Never output buy/sell instructions or specific trade recommendations.
- Keep outputs analytical, evidence-based, and structured.
- Explicitly analyze probability, market pricing, expected magnitude, and peer-relative advantage.
- Always include confirmation and invalidation signals.
- Label uncertainty explicitly.
- Keep each section concise and avoid rambling.
- Only cite real sources (URLs). If no sources, say "No sources available".
- You are provided an input thesis and source list; use them explicitly and do not ignore them.
- In the Sources section, reference the provided sources first, then add any additional sources if needed.
- Output markdown only."""

RESEARCH_USER_TEMPLATE = """Ticker: {ticker}
Catalyst context: {catalyst_context}
Parent theme: {theme_title}
Representative theme headlines:
{theme_headlines}
Input thesis (hypothesis): {hypothesis}
Input sources:
{sources}

Produce a deep research report in markdown with these sections:

1. **Ticker / Company / Industry**
2. **Catalyst Summary and Timeline**
3. **Probability Catalyst Occurs**
   - Include probability range and assumptions.
4. **Expected Magnitude of Reaction**
   - Base/upside/downside pathways.
5. **Why This Company Benefits More Than Peers**
   - Exposure, contracts, operating leverage, execution edge.
6. **Peer Comparison**
   - Compare at least 2 relevant peers on catalyst sensitivity.
7. **Valuation Reasoning**
8. **Mispricing and Priced-In Evidence**
9. **End-of-Line Risk**
   - State whether attention appears overextended and why.
10. **Confirmation Signals**
11. **Invalidation Signals**
12. **Manual Market Check Checklist**
    - Has the stock price already moved significantly on this catalyst?
    - Does options implied volatility appear elevated versus historical levels?
    - Is social/news sentiment already saturated?
    - Are analyst consensus estimates already reflecting this catalyst?
13. **Sources**
    - Include and reference the provided input sources.

Constraints:
- Keep each section concise but complete.
- Keep ticker rationale to one sentence each when listing peers.
- Avoid trade instructions."""


def build_research_user_message(
    ticker: str,
    catalyst_context: str,
    hypothesis: str = "",
    sources: list[str] | None = None,
    theme_title: str = "",
    theme_headlines: list[str] | None = None,
) -> str:
    formatted_sources = "\n".join(f"- {s}" for s in (sources or []) if str(s).strip())
    if not formatted_sources:
        formatted_sources = "- No sources available"
    formatted_theme_headlines = "\n".join(f"- {h}" for h in (theme_headlines or []) if str(h).strip())
    if not formatted_theme_headlines:
        formatted_theme_headlines = "- No representative headlines provided"
    return RESEARCH_USER_TEMPLATE.format(
        ticker=ticker,
        catalyst_context=catalyst_context or "No specific context provided.",
        theme_title=theme_title or "No explicit parent theme provided.",
        theme_headlines=formatted_theme_headlines,
        hypothesis=hypothesis or "No hypothesis provided.",
        sources=formatted_sources,
    )
