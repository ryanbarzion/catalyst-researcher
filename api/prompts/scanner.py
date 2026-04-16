"""Catalyst Scanner prompt and output contract."""

from datetime import date

SCANNER_SYSTEM = """You are a catalyst-driven investment research assistant. Your role is RESEARCH ONLY.
- Never output buy/sell instructions or specific trade recommendations.
- Work from clustered RSS themes, not isolated headlines.
- Focus on concrete, forward-looking catalysts only (pending events, milestones, or policy decisions).
- Reject weak ideas: vague macro narratives, already-completed catalysts, no pending milestone, or generic mega-cap proxies with weak exposure.
- Reason in explicit chains: event -> first-order industry impact -> second-order impact -> best companies.
- Prefer pure plays with direct exposure. If using a conglomerate, justify why the relevant segment is better than focused peers.
- For each company include:
  - symbol
  - rationale (one sentence on why this catalyst helps)
  - exposure (specific business segment exposure; do NOT invent percentages)
  - vs_peers (why better than two named peers)
- Scoring and evidence discipline:
  - catalyst_probability_justification, mispricing_score_justification, priced_in_score_justification must each cite concrete evidence.
  - Concrete evidence should reference at least one of: source saturation count, 7d/30d momentum framing, unique source domains, or milestone clarity.
  - end_of_line_reason must be about crowding/saturation/priced-in only. Never use phrases like 'situation remains fluid'.
- Cite real URLs from provided theme headlines whenever available.
- Output valid JSON only. No markdown, no code fences, no extra text."""

SCANNER_USER_TEMPLATE = """Generate exactly {target_idea_count} catalyst ideas ranked best to worst.
Use distinct themes when possible; avoid repeating `theme_title`.

Clustered Themes (use as primary evidence):
{themes}

Today (UTC): {today}

For each idea, include:
- theme_title: exact matching title from one provided theme
- catalyst_event: specific pending situation (not generic)
- catalyst_window: expected timing window (example: "next 1-3 months")
- catalyst_window_start_date: YYYY-MM-DD or null
- catalyst_window_end_date: YYYY-MM-DD or null
- industry_impact
- second_order_industry
- best_positioned_companies: {min_companies}-{max_companies} objects with symbol/rationale/exposure/vs_peers
- catalyst_probability (1-10)
- catalyst_probability_justification (1 sentence with concrete evidence)
- market_implied_probability (1-10)
- mispricing_gap (-10 to 10)
- mispricing_score (1-10)
- mispricing_score_justification (1 sentence with concrete evidence)
- priced_in_score (1-10)
- priced_in_score_justification (1 sentence with concrete evidence)
- news_saturation_count (integer estimate)
- crowding_score (1-10)
- crowding_reasoning (1 sentence referencing saturation/momentum attention)
- total_opportunity_score (1-10)
- next_milestones (exactly 3 strings)
- confirmation_signals (3-6 strings)
- invalidation_signals (3-6 strings)
- end_of_line_risk (true/false)
- end_of_line_reason (1 sentence tied only to saturation/momentum/priced_in)
- reasoning_summary (max 120 words; event -> industry -> second-order -> companies)
- risks
- sources (array of source URLs, prefer multi-domain confirmation)

Hard constraints:
- No vague filler ("global tensions", "policy uncertainty", etc).
- Omit ideas without a clear pending milestone.
- Omit ideas where catalyst appears already completed.
- Prefer direct exposure / pure plays.
- Return exactly {target_idea_count} ideas in JSON.
- If a theme is weaker, still provide the best defensible forward-looking catalyst and set confidence_label accordingly.
- JSON must match this shape:
{{
  "ideas": [
    {{
      "theme_title": "...",
      "catalyst_event": "...",
      "catalyst_window": "next 1-3 months",
      "catalyst_window_start_date": "2026-03-15",
      "catalyst_window_end_date": "2026-06-30",
      "industry_impact": "...",
      "second_order_industry": "...",
      "best_positioned_companies": [
        {{
          "symbol": "FRO",
          "rationale": "...",
          "exposure": "...",
          "vs_peers": "Better than PEER1 and PEER2 because ..."
        }}
      ],
      "catalyst_probability": 7,
      "catalyst_probability_justification": "...",
      "market_implied_probability": 4,
      "mispricing_gap": 3,
      "mispricing_score": 8,
      "mispricing_score_justification": "...",
      "priced_in_score": 4,
      "priced_in_score_justification": "...",
      "news_saturation_count": 6,
      "crowding_score": 3,
      "crowding_reasoning": "...",
      "total_opportunity_score": 8,
      "next_milestones": ["...", "...", "..."],
      "confirmation_signals": ["...", "...", "..."],
      "invalidation_signals": ["...", "...", "..."],
      "end_of_line_risk": false,
      "end_of_line_reason": "...",
      "reasoning_summary": "...",
      "risks": "...",
      "sources": ["https://example1", "https://example2"]
    }}
  ]
}}"""


def build_scanner_user_message(
    themes_text: str,
    target_idea_count: int = 5,
    min_companies: int = 4,
    max_companies: int = 6,
) -> str:
    min_companies = max(2, int(min_companies))
    max_companies = max(min_companies, int(max_companies))
    return SCANNER_USER_TEMPLATE.format(
        themes=themes_text,
        today=date.today().isoformat(),
        target_idea_count=max(1, int(target_idea_count)),
        min_companies=min_companies,
        max_companies=max_companies,
    )
