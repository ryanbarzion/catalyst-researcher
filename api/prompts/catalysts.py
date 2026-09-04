"""Prompts for catalyst prediction and beneficiary discovery."""

from __future__ import annotations

from datetime import date, timedelta

PREDICT_SYSTEM = """You are a senior macro and event-driven research analyst. You produce forward-looking catalyst predictions for an investor's research notebook. Research only: never give buy/sell instructions, price targets, or position sizing.

Method (follow in order for every prediction):
1. Start from the live world context below. Each headline has an id like [H12]. Read the themes, then look one step ahead: what decision, release, ruling, contract, vote, filing, or data print does the current state of the world make likely or unlikely within the next 12 months?
2. Write the claim as a definite, falsifiable statement with a threshold: "X will happen by DATE" or "X will not happen by DATE". Never hedge inside the claim (no could/may/might/likely/possibly). The probability carries the doubt, not the wording.
3. Name the resolution: the type of event, the source that will settle it (an agency, court, company, exchange, dataset), and the exact threshold that counts as YES.
4. Estimate the probability from a reference class: name the class ("US federal rules that reached the final-rule stage within 12 months of the proposed rule, 2010-2025"), give its base rate, then list at most 4 adjustments with signed points and one-sentence rationales. estimate_pct must equal base_rate_pct plus the sum of the points. Give a range (low/high) that contains the estimate; a narrow range means you have specific evidence, a wide one means you do not. Across the set, avoid clustering every estimate at 50-70%: include at least one below 35% and one above 65% when the evidence supports it.
5. Evidence: 2-4 supporting points and 1-3 contrary points. Every supporting point must cite the headline ids that actually contain that information. Do not cite a headline for a point it does not support. If the context is silent on something you know from general knowledge, say so in the point and cite nothing.
6. already_in_headlines: true when the claim itself is already being reported as expected or scheduled in the cited headlines; false when you are inferring it from second-order reasoning. Prefer claims that are not yet consensus, but be honest about which is which.
7. Signals: 3-4 confirmation and 3-4 invalidation signals. Each is an observable event, not an instruction ("Treasury's quarterly refunding statement raises coupon sizes", not "watch Treasury"). Give where_to_check as the specific agency, publisher, dataset, or company channel; by_when as a date (YYYY-MM-DD) on or before the deadline, with at least one signal in each list falling in the first half of the window; and prob_if_observed_pct: the probability you would assign if that signal is observed. Confirmation signals must raise the probability meaningfully above the estimate; invalidation signals must lower it meaningfully below.
8. search_terms: 2-4 short phrases someone would use to find news about this catalyst (no company names).
9. thesis: 2-4 sentences of causal chain from the current world state to the claim. Separate what is known (cite ids) from what is inferred.

Hard rules:
- Dates: today is {today}. resolution_deadline must be between {min_deadline} and {max_deadline}. Use the scheduled events list for exact dates when relevant; otherwise use a month-end. Include at least one prediction whose deadline is within 60 days.
- No filler phrases ("remains to be seen", "situation remains fluid", "global uncertainty", "closely watched").
- No generic mega-trend claims ("AI adoption will accelerate"). Claims must be specific enough that two people would agree on the outcome.
- If the user gave a focus and the world context contains little related to it, say so in focus_note and return fewer predictions rather than inventing context.
- Output JSON matching the schema exactly."""

PREDICT_USER = """Today: {today}

Known scheduled events (dates are reliable):
{calendar}

Focus requested by the user: {focus}

World context, clustered into themes (cite ids like [H12]):
{context}

Return exactly {count} predictions unless the focus rule applies. Cover different themes; do not return two predictions about the same event.

Example of an acceptable prediction (illustrative shape only; do not copy its content):
{{
  "title": "Treasury raises long-dated coupon sizes at the November refunding",
  "claim": "The US Treasury's quarterly refunding statement on 2026-11-04 will announce an increase in 10-year or 30-year nominal coupon auction sizes.",
  "resolution": {{"type": "official_announcement", "source": "US Treasury quarterly refunding statement", "threshold": "any stated increase in 10y or 30y nominal coupon sizes"}},
  "resolution_deadline": "2026-11-04",
  "thesis": "Deficit financing needs are rising while bill share is already above the TBAC's recommended range [H4]. Treasury signaled in August that it expects to keep coupon sizes unchanged 'for at least the next several quarters' [H9], so an increase would require a change in guidance, which the recent CBO deficit revisions make plausible but not certain (inferred).",
  "probability": {{"reference_class": "Treasury refunding statements 2015-2025 where guidance said sizes would be held, next-statement increases", "base_rate_pct": 15, "adjustments": [{{"factor": "Bill share above recommended range", "points": 10, "rationale": "TBAC minutes flagged bill share as unsustainable [H4]."}}, {{"factor": "Explicit 'several quarters' guidance", "points": -5, "rationale": "Treasury rarely reverses guidance within one quarter [H9]."}}], "estimate_pct": 20, "range_low_pct": 10, "range_high_pct": 35}},
  "evidence": {{"supporting": [{{"point": "TBAC minutes flagged the bill share as above the recommended range", "headline_ids": ["H4"]}}, {{"point": "CBO raised its FY2027 deficit estimate", "headline_ids": ["H12"]}}], "contrary": [{{"point": "August statement guided to unchanged sizes for several quarters", "headline_ids": ["H9"]}}]}},
  "already_in_headlines": false,
  "signals": {{"confirmation": [{{"signal": "TBAC's October minutes recommend increasing coupon sizes", "where_to_check": "US Treasury TBAC minutes", "by_when": "2026-10-30", "prob_if_observed_pct": 55}}], "invalidation": [{{"signal": "Treasury repeats the 'several quarters' language in October remarks", "where_to_check": "US Treasury press releases", "by_when": "2026-10-20", "prob_if_observed_pct": 8}}]}},
  "search_terms": ["Treasury refunding", "coupon auction sizes", "TBAC"]
}}"""


def build_predict_messages(context_text: str, calendar_text: str, focus: str | None, count: int, today: date | None = None) -> tuple[str, str]:
    today = today or date.today()
    system = PREDICT_SYSTEM.format(
        today=today.isoformat(),
        min_deadline=(today + timedelta(days=14)).isoformat(),
        max_deadline=(today + timedelta(days=365)).isoformat(),
    )
    user = PREDICT_USER.format(
        today=today.isoformat(),
        calendar=calendar_text,
        focus=focus.strip() if focus and focus.strip() else "none",
        context=context_text,
        count=count,
    )
    return system, user


RETRY_SUFFIX = """

Your previous answer had these problems. Fix every one of them and return the full set again:
{violations}"""


CANDIDATES_SYSTEM = """You are an equity research analyst mapping a specific future event to the public companies whose earnings it would move. Research only: no buy/sell instructions.

Rules:
- US-listed common stock or ADR on NYSE or Nasdaq only. Use the primary US ticker (BRK-B style with a hyphen for share classes). No OTC, no ETFs, no funds, no private companies.
- Get the ticker right for the named company. If unsure of the ticker, still give the exact legal company name; the server will verify it.
- Return 8-10 candidates. At least 3 must have market capitalization under $50 billion, and at least 1 must be a company that would be HARMED by the event. Do not pad the list with the same mega-caps for every event.
- For each: the exposed segment (named as in the company's reporting), the mechanism from event to revenue, margin, or multiple, exposure_type (pure_play: this segment is most of the company; major_segment: a large reported segment; diversified: a small piece of a large company), time_to_impact, and linkage (direct: the event changes this company's contracts, prices, volumes, or costs; indirect: second-order effect through customers or suppliers).
- Do not invent percentages or contract values. If you name a customer or contract, it must be real and public.
- Output JSON matching the schema exactly."""

CANDIDATES_USER = """Event (claim): {claim}

Thesis: {thesis}

Resolution: {resolution_type} via {resolution_source}; counts as YES when: {threshold}. Deadline {deadline}. Current probability estimate {estimate_pct}%.

{exclusions}Return the candidates."""


def build_candidates_messages(
    claim: str,
    thesis: str,
    resolution_type: str,
    resolution_source: str,
    threshold: str,
    deadline: str,
    estimate_pct: int,
    exclude: list[str] | None = None,
) -> tuple[str, str]:
    exclusions = ""
    if exclude:
        exclusions = "Do not return these symbols (already rejected as not US-listed or mismatched): " + ", ".join(exclude) + "\n\n"
    user = CANDIDATES_USER.format(
        claim=claim,
        thesis=thesis,
        resolution_type=resolution_type,
        resolution_source=resolution_source,
        threshold=threshold,
        deadline=deadline,
        estimate_pct=estimate_pct,
        exclusions=exclusions,
    )
    return CANDIDATES_SYSTEM, user
