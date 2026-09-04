"""Canned model output for LLM_MOCK=1 so the whole stack runs without a key."""

from __future__ import annotations

import re
from datetime import date, timedelta
from typing import Any


def _d(days: int) -> str:
    return (date.today() + timedelta(days=days)).isoformat()


def _headline_ids(user_prompt: str, n: int) -> list[str]:
    """Ids of headlines listed in the context block (line-start), not ids mentioned in instructions."""
    ids = re.findall(r"^\s*\[(H\d+)\]", user_prompt, re.M)
    if len(ids) < 3:
        scrubbed = re.sub(r"cite ids like \[H\d+\]", "", user_prompt)
        ids = re.findall(r"\[(H\d+)\]", scrubbed)
    return ids[:n] if ids else []


def _predictions(user_prompt: str) -> dict[str, Any]:
    ids = _headline_ids(user_prompt, 12) or ["H1", "H2", "H3"]

    def pick(*idx: int) -> list[str]:
        return [ids[i % len(ids)] for i in idx]

    return {
        "focus_note": "",
        "predictions": [
            {
                "title": "FOMC holds rates at the October meeting",
                "claim": "The Federal Open Market Committee will leave the federal funds target range unchanged at its 2026-10-28 decision.",
                "resolution": {"type": "scheduled_event", "source": "Federal Reserve FOMC statement", "threshold": "statement keeps the target range unchanged"},
                "resolution_deadline": _d(55),
                "thesis": "Recent labor data has been mixed rather than weak, and several officials have described policy as close to neutral. A hold is the path of least resistance unless payrolls deteriorate sharply before the meeting.",
                "probability": {
                    "reference_class": "FOMC meetings 2015-2025 where the prior meeting's statement signaled a data-dependent pause",
                    "base_rate_pct": 60,
                    "adjustments": [
                        {"factor": "Jobless claims at multi-month lows", "points": 8, "rationale": "Low claims reduce urgency to ease."},
                        {"factor": "Political pressure for cuts", "points": -4, "rationale": "Public calls for cuts raise the odds of a dovish surprise."},
                    ],
                    "estimate_pct": 64,
                    "range_low_pct": 52,
                    "range_high_pct": 74,
                },
                "evidence": {
                    "supporting": [
                        {"point": "Jobless claims fell to the lowest level since mid-May", "headline_ids": pick(0)},
                        {"point": "The August jobs report is due and expectations are for modest growth", "headline_ids": pick(1)},
                    ],
                    "contrary": [{"point": "Senior officials have publicly urged lower rates", "headline_ids": pick(2)}],
                },
                "already_in_headlines": True,
                "signals": {
                    "confirmation": [
                        {"signal": "September CPI prints at or above 3.0% year over year", "where_to_check": "BLS CPI release", "by_when": _d(35), "prob_if_observed_pct": 80},
                        {"signal": "Fed officials describe policy as 'well positioned' in speeches during the blackout run-up", "where_to_check": "Federal Reserve speeches page", "by_when": _d(45), "prob_if_observed_pct": 75},
                    ],
                    "invalidation": [
                        {"signal": "Nonfarm payrolls print below zero for the month", "where_to_check": "BLS Employment Situation", "by_when": _d(30), "prob_if_observed_pct": 30},
                        {"signal": "FOMC minutes show a majority favoring a cut at the next meeting", "where_to_check": "Federal Reserve FOMC minutes", "by_when": _d(40), "prob_if_observed_pct": 25},
                    ],
                },
                "search_terms": ["FOMC decision", "rate hold", "federal funds"],
            },
            {
                "title": "Pentagon awards a second multi-year interceptor production agreement",
                "claim": "The Department of Defense will announce a multi-year procurement award for air-defense interceptors worth at least $5 billion by 2027-03-31.",
                "resolution": {"type": "official_announcement", "source": "Defense.gov contract announcements", "threshold": "a multi-year interceptor award of $5B or more"},
                "resolution_deadline": _d(200),
                "thesis": "Recent seven-year agreements to triple PAC-3 output show the department is shifting to multi-year buys for munitions. Demand from allies and depleted stocks make a second award for a different interceptor family the natural next step.",
                "probability": {
                    "reference_class": "Major munitions programs after a first multi-year award, 2018-2025, receiving a second family award within 9 months",
                    "base_rate_pct": 30,
                    "adjustments": [
                        {"factor": "Budget language explicitly funds multi-year munitions", "points": 15, "rationale": "Appropriations already authorize multi-year contracting authority."},
                        {"factor": "Industrial base constraints", "points": -5, "rationale": "Suppliers may not be able to commit to volumes."},
                    ],
                    "estimate_pct": 40,
                    "range_low_pct": 25,
                    "range_high_pct": 55,
                },
                "evidence": {
                    "supporting": [
                        {"point": "Seven-year agreements with General Dynamics and Lockheed Martin to triple PAC-3 output", "headline_ids": pick(3)},
                        {"point": "Army launches laser production with a large contract award", "headline_ids": pick(4)},
                    ],
                    "contrary": [{"point": "Cheaper interceptor competitions may delay large awards", "headline_ids": pick(5)}],
                },
                "already_in_headlines": False,
                "signals": {
                    "confirmation": [
                        {"signal": "A sources-sought or RFP for multi-year interceptor production is posted", "where_to_check": "SAM.gov", "by_when": _d(90), "prob_if_observed_pct": 65},
                        {"signal": "Missile Defense Agency budget justification lists a new multi-year line", "where_to_check": "DoD Comptroller budget materials", "by_when": _d(150), "prob_if_observed_pct": 60},
                    ],
                    "invalidation": [
                        {"signal": "Continuing resolution blocks new multi-year starts", "where_to_check": "Congress.gov appropriations text", "by_when": _d(60), "prob_if_observed_pct": 15},
                        {"signal": "GAO report questions interceptor industrial base capacity", "where_to_check": "GAO reports", "by_when": _d(120), "prob_if_observed_pct": 25},
                    ],
                },
                "search_terms": ["interceptor multiyear procurement", "missile defense contract", "munitions production"],
            },
            {
                "title": "Jackdaw gas field receives final approval",
                "claim": "UK regulators will grant final consent for the Jackdaw gas field development by 2026-12-31.",
                "resolution": {"type": "official_announcement", "source": "North Sea Transition Authority and DESNZ announcements", "threshold": "published consent for Jackdaw"},
                "resolution_deadline": _d(115),
                "thesis": "Reporting indicates approval is expected within weeks after a revised environmental assessment. The remaining risk is legal challenge rather than regulatory intent.",
                "probability": {
                    "reference_class": "UK offshore projects re-submitted after a court-ordered environmental reassessment, 2021-2025",
                    "base_rate_pct": 55,
                    "adjustments": [
                        {"factor": "Government publicly signals approval", "points": 20, "rationale": "Ministers have described the field as strategic."},
                        {"factor": "Active litigation by campaign groups", "points": -10, "rationale": "Judicial review could delay consent past year-end."},
                    ],
                    "estimate_pct": 65,
                    "range_low_pct": 50,
                    "range_high_pct": 80,
                },
                "evidence": {
                    "supporting": [
                        {"point": "Jackdaw gas field set to be approved in weeks", "headline_ids": pick(6)},
                        {"point": "Energy security remains a stated government priority", "headline_ids": pick(7)},
                    ],
                    "contrary": [{"point": "Campaign groups have said they will challenge any approval", "headline_ids": []}],
                },
                "already_in_headlines": True,
                "signals": {
                    "confirmation": [
                        {"signal": "NSTA publishes the revised environmental statement decision", "where_to_check": "North Sea Transition Authority", "by_when": _d(45), "prob_if_observed_pct": 85},
                        {"signal": "Energy secretary states in Parliament that consent will be granted this year", "where_to_check": "Hansard", "by_when": _d(50), "prob_if_observed_pct": 80},
                    ],
                    "invalidation": [
                        {"signal": "A judicial review application is accepted by the Court of Session", "where_to_check": "Scottish Courts and Tribunals", "by_when": _d(60), "prob_if_observed_pct": 35},
                        {"signal": "The operator announces a further delay to the revised environmental submission", "where_to_check": "Shell plc press releases", "by_when": _d(40), "prob_if_observed_pct": 30},
                    ],
                },
                "search_terms": ["Jackdaw gas field", "North Sea approval", "NSTA consent"],
            },
            {
                "title": "Nuclear-powered container ship study leads to a design contract",
                "claim": "A classification society or shipbuilder will announce a funded design contract for a nuclear-powered commercial container ship by 2027-06-30.",
                "resolution": {"type": "official_announcement", "source": "Company press release from a shipbuilder or class society", "threshold": "a signed, funded design contract (not a memorandum of understanding)"},
                "resolution_deadline": _d(300),
                "thesis": "Feasibility studies are moving from concept to corridor-level planning. Design contracts usually follow within a year of a multi-party corridor study, but funding and regulatory gaps make this a minority outcome within the window.",
                "probability": {
                    "reference_class": "Maritime propulsion concepts that completed a corridor feasibility study, 2015-2025, reaching a funded design contract within 12 months",
                    "base_rate_pct": 20,
                    "adjustments": [
                        {"factor": "Multiple corridor studies announced in 2026", "points": 8, "rationale": "Parallel efforts raise the chance one converts."},
                        {"factor": "No IMO framework for civilian nuclear propulsion", "points": -6, "rationale": "Regulatory uncertainty delays commitments."},
                    ],
                    "estimate_pct": 22,
                    "range_low_pct": 10,
                    "range_high_pct": 35,
                },
                "evidence": {
                    "supporting": [
                        {"point": "A corridor project will study nuclear-powered container routes", "headline_ids": pick(8)},
                        {"point": "Shipping decarbonization pressure continues to rise", "headline_ids": pick(9)},
                    ],
                    "contrary": [{"point": "No regulatory framework yet exists for civilian nuclear ships", "headline_ids": []}],
                },
                "already_in_headlines": False,
                "signals": {
                    "confirmation": [
                        {"signal": "IMO working group publishes draft guidelines for nuclear merchant ships", "where_to_check": "IMO meeting summaries", "by_when": _d(150), "prob_if_observed_pct": 40},
                        {"signal": "A classification society issues approval-in-principle for a nuclear container ship design", "where_to_check": "ABS or Lloyd's Register press releases", "by_when": _d(120), "prob_if_observed_pct": 45},
                    ],
                    "invalidation": [
                        {"signal": "The corridor study is paused or defunded", "where_to_check": "gCaptain and participant press releases", "by_when": _d(120), "prob_if_observed_pct": 8},
                        {"signal": "A participating port authority withdraws from the corridor project", "where_to_check": "Port authority press releases", "by_when": _d(90), "prob_if_observed_pct": 12},
                    ],
                },
                "search_terms": ["nuclear container ship", "maritime nuclear propulsion", "shipping decarbonization"],
            },
        ],
    }


def _candidates(user_prompt: str) -> dict[str, Any]:
    lowered = user_prompt.lower()
    if "interceptor" in lowered or "missile" in lowered or "defense" in lowered:
        return {
            "candidates": [
                {"ticker": "LMT", "company_name": "Lockheed Martin Corporation", "direction": "benefits", "exposure_type": "major_segment", "segment": "Missiles and Fire Control", "mechanism": "PAC-3 and THAAD interceptor volumes flow directly into segment revenue and margin.", "time_to_impact": "2-4q", "linkage": "direct"},
                {"ticker": "RTX", "company_name": "RTX Corporation", "direction": "benefits", "exposure_type": "major_segment", "segment": "Raytheon", "mechanism": "SM-6 and Patriot radar production scales with interceptor buys.", "time_to_impact": "2-4q", "linkage": "direct"},
                {"ticker": "KTOS", "company_name": "Kratos Defense & Security Solutions", "direction": "benefits", "exposure_type": "pure_play", "segment": "Unmanned Systems and target drones", "mechanism": "Interceptor testing requires target drones; higher test tempo raises orders.", "time_to_impact": "1-2q", "linkage": "indirect"},
                {"ticker": "AVAV", "company_name": "AeroVironment", "direction": "benefits", "exposure_type": "pure_play", "segment": "Loitering munitions", "mechanism": "Multi-year munitions authority extends to loitering munitions programs.", "time_to_impact": "2-4q", "linkage": "indirect"},
                {"ticker": "MRCY", "company_name": "Mercury Systems", "direction": "benefits", "exposure_type": "pure_play", "segment": "Processing subsystems", "mechanism": "Radar and seeker processing content per interceptor.", "time_to_impact": "2-4q", "linkage": "direct"},
                {"ticker": "HWM", "company_name": "Howmet Aerospace", "direction": "benefits", "exposure_type": "diversified", "segment": "Engineered structures", "mechanism": "Cast components for missile bodies are a small share of revenue.", "time_to_impact": ">1y", "linkage": "indirect"},
                {"ticker": "SPY", "company_name": "SPDR S&P 500 ETF Trust", "direction": "benefits", "exposure_type": "diversified", "segment": "Index", "mechanism": "Broad exposure.", "time_to_impact": ">1y", "linkage": "indirect"},
                {"ticker": "RHM", "company_name": "Rheinmetall AG", "direction": "benefits", "exposure_type": "major_segment", "segment": "Weapon and Ammunition", "mechanism": "Allied munitions demand.", "time_to_impact": "2-4q", "linkage": "direct"},
                {"ticker": "DAL", "company_name": "Delta Air Lines", "direction": "harmed", "exposure_type": "diversified", "segment": "Mainline passenger", "mechanism": "Higher defense spending crowds out discretionary budgets only marginally; second-order fuel effects.", "time_to_impact": ">1y", "linkage": "indirect"},
            ]
        }
    return {
        "candidates": [
            {"ticker": "SHEL", "company_name": "Shell plc", "direction": "benefits", "exposure_type": "diversified", "segment": "Integrated Gas", "mechanism": "Operator of the Jackdaw field; consent unlocks first gas and reserve bookings.", "time_to_impact": ">1y", "linkage": "direct"},
            {"ticker": "TDW", "company_name": "Tidewater Inc.", "direction": "benefits", "exposure_type": "pure_play", "segment": "Offshore support vessels", "mechanism": "North Sea development activity raises day rates for support vessels.", "time_to_impact": "2-4q", "linkage": "indirect"},
            {"ticker": "OII", "company_name": "Oceaneering International", "direction": "benefits", "exposure_type": "major_segment", "segment": "Subsea Robotics", "mechanism": "ROV and subsea services demand for tie-back construction.", "time_to_impact": "2-4q", "linkage": "direct"},
            {"ticker": "HAL", "company_name": "Halliburton Company", "direction": "benefits", "exposure_type": "diversified", "segment": "Completion and Production", "mechanism": "Well completion services for the field's production wells.", "time_to_impact": ">1y", "linkage": "direct"},
            {"ticker": "FTI", "company_name": "TechnipFMC", "direction": "benefits", "exposure_type": "major_segment", "segment": "Subsea", "mechanism": "Subsea production systems awards typically follow consent within two quarters.", "time_to_impact": "1-2q", "linkage": "direct"},
            {"ticker": "NFE", "company_name": "New Fortress Energy", "direction": "harmed", "exposure_type": "pure_play", "segment": "LNG imports", "mechanism": "More domestic UK gas supply weakens the case for imported LNG cargoes at the margin.", "time_to_impact": ">1y", "linkage": "indirect"},
            {"ticker": "XOM", "company_name": "Exxon Mobil Corporation", "direction": "benefits", "exposure_type": "diversified", "segment": "Upstream", "mechanism": "Sentiment read-through for North Sea approvals.", "time_to_impact": ">1y", "linkage": "indirect"},
            {"ticker": "GLD", "company_name": "SPDR Gold Trust", "direction": "harmed", "exposure_type": "diversified", "segment": "n/a", "mechanism": "n/a", "time_to_impact": ">1y", "linkage": "indirect"},
        ]
    }


def _research(user_prompt: str) -> dict[str, Any]:
    ids = re.findall(r"\[(E\d+)\]", user_prompt)
    e = lambda i: [ids[i % len(ids)]] if ids else []  # noqa: E731
    return {
        "summary": "The catalyst reaches this company through a reported segment that is large enough to matter, but the stock has already moved with the sector and about a third of recent headlines mention the event. The setup is partially reflected in the price.",
        "catalyst_link": {"segment": "Primary exposed segment", "mechanism": "Award volumes raise segment revenue over four to six quarters with modest margin expansion.", "materiality": "medium", "rationale": "The segment is roughly a quarter of revenue and the event would add a low-double-digit percentage to its backlog."},
        "what_must_happen": [
            {"step": "Budget authority for multi-year procurement is enacted", "status": "done", "evidence_ids": e(0)},
            {"step": "Solicitation is issued", "status": "pending", "evidence_ids": []},
            {"step": "Award announced and backlog booked", "status": "pending", "evidence_ids": []},
            {"step": "Deliveries begin and revenue is recognized", "status": "unknown", "evidence_ids": []},
        ],
        "catalyst_probability": {"carried_pct": 40, "revised_pct": 40, "revision_reason": ""},
        "company_capture": {"probability_pct": 70, "rationale": "The company is one of two qualified producers, so an award almost certainly includes it."},
        "priced_in": {"verdict": "partial", "rationale": "Relative return vs SPY over 3 months is +4.8% and 0.33 of recent company headlines mention the catalyst, consistent with partial pricing.", "evidence_ids": e(1), "disagrees_with_prior_because": ""},
        "key_dates": [
            {"date": _d(20), "event": "Quarterly earnings call", "why_it_matters": "Management commentary on production capacity and multi-year awards."},
            {"date": _d(55), "event": "FOMC decision", "why_it_matters": "Rates affect the multiple more than the fundamentals here."},
            {"date": _d(120), "event": "Budget submission", "why_it_matters": "Line items reveal whether the award is funded."},
        ],
        "signals": {
            "confirmation": [
                {"signal": "Company raises segment capacity guidance on the earnings call", "where_to_check": "Company investor relations transcript", "by_when": _d(25), "prob_if_observed_pct": 55},
                {"signal": "SAM.gov posts a multi-year solicitation naming the program", "where_to_check": "SAM.gov", "by_when": _d(90), "prob_if_observed_pct": 65},
            ],
            "invalidation": [
                {"signal": "Continuing resolution language bars new multi-year starts", "where_to_check": "Congress.gov", "by_when": _d(60), "prob_if_observed_pct": 15},
                {"signal": "Competitor announces a sole-source award for the same requirement", "where_to_check": "Defense.gov contract announcements", "by_when": _d(150), "prob_if_observed_pct": 20},
            ],
        },
        "risks": [
            {"risk": "Supply constraints on solid rocket motors cap deliveries", "severity": "medium", "mitigant": "Second-source qualification underway"},
            {"risk": "Award slips beyond the deadline", "severity": "medium", "mitigant": "none"},
            {"risk": "Margin dilution from fixed-price terms", "severity": "low", "mitigant": "Multi-year pricing usually includes economic price adjustment"},
        ],
    }


def fixture_for(name: str, user_prompt: str) -> dict[str, Any]:
    if name == "predictions":
        return _predictions(user_prompt)
    if name == "candidates":
        return _candidates(user_prompt)
    if name == "research":
        return _research(user_prompt)
    raise KeyError(f"no fixture for {name}")
