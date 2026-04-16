"""Future Catalysts Probability prompts."""

from datetime import date

FUTURE_CATALYST_SYSTEM = """You are a catalyst-driven investment research assistant. Your role is RESEARCH ONLY.
- Never output buy/sell instructions or specific trade recommendations.
- Focus on forward-looking catalysts that are NOT yet widely in the news but can be predicted from economics, geopolitics, data, logic, and probabilities.
- Use your knowledge of current affairs, macro trends, policy dynamics, and structural forces to infer plausible future catalysts.
- Each prediction must include a specific percentage probability (1-99) with clear reasoning for why that probability was assigned.
- Output valid JSON only. No markdown, no code fences, no extra text."""

FUTURE_CATALYST_USER_TEMPLATE = """Generate 3-5 future catalyst predictions that are NOT yet in the headlines but can be inferred from what is going on in the world.

World context (recent headlines and developments):
{world_context}
{user_context_section}

Today (UTC): {today}

For each prediction, provide:
- catalyst_title: short descriptive title
- catalyst_description: analysis of why this catalyst could happen (economics, geopolitics, data, logic)
- probability_pct: integer 1-99 (specific percentage)
- probability_reasoning: why that probability was assigned (cite factors, uncertainty, base rates)
- time_horizon: e.g. "6-12 months", "next quarter"
- confirmation_signals: 3-5 strings (what would confirm this catalyst is materializing)
- invalidation_signals: 3-5 strings (what would invalidate or reduce probability)

Output JSON only:
{{
  "predictions": [
    {{
      "catalyst_title": "...",
      "catalyst_description": "...",
      "probability_pct": 35,
      "probability_reasoning": "...",
      "time_horizon": "6-12 months",
      "confirmation_signals": ["...", "...", "..."],
      "invalidation_signals": ["...", "...", "..."]
    }}
  ]
}}"""

STOCKS_FOR_CATALYST_SYSTEM = """You are a catalyst-driven investment research assistant. Your role is RESEARCH ONLY.
- Never output buy/sell instructions or specific trade recommendations.
- Given a predicted catalyst, identify 4-6 public companies that would benefit if it occurs.
- For each: symbol, rationale (one sentence), exposure (specific business segment; do NOT invent percentages).
- Prefer pure plays with direct exposure. Output valid JSON only."""

STOCKS_FOR_CATALYST_USER_TEMPLATE = """Catalyst: {catalyst_title}

Analysis: {catalyst_description}

Probability reasoning: {probability_reasoning}

Return 4-6 stocks that would benefit if this catalyst occurs. JSON only:
{{
  "stocks": [
    {{"symbol": "TICK", "rationale": "...", "exposure": "..."}}
  ]
}}"""


def build_future_catalyst_user_message(
    world_context: str,
    user_context: str = "",
) -> str:
    user_context_section = ""
    if user_context.strip():
        user_context_section = f"\nAdditional context from user:\n{user_context.strip()}\n"
    return FUTURE_CATALYST_USER_TEMPLATE.format(
        world_context=world_context or "No world context provided.",
        user_context_section=user_context_section,
        today=date.today().isoformat(),
    )


def build_stocks_for_catalyst_user_message(
    catalyst_title: str,
    catalyst_description: str,
    probability_reasoning: str,
) -> str:
    return STOCKS_FOR_CATALYST_USER_TEMPLATE.format(
        catalyst_title=catalyst_title,
        catalyst_description=catalyst_description,
        probability_reasoning=probability_reasoning,
    )
