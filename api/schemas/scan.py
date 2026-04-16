import json
import re
import time
from datetime import date
from pathlib import Path
from typing import Any

from pydantic import BaseModel, Field


# region agent log
# Resolve debug log path relative to project root
_DEBUG_LOG_PATH = Path(__file__).resolve().parents[2] / "debug-874476.log"


def _debug_log(
    run_id: str,
    hypothesis_id: str,
    location: str,
    message: str,
    data: dict[str, Any],
) -> None:
    payload = {
        "sessionId": "874476",
        "runId": run_id,
        "hypothesisId": hypothesis_id,
        "location": location,
        "message": message,
        "data": data,
        "timestamp": int(time.time() * 1000),
    }
    try:
        with _DEBUG_LOG_PATH.open("a", encoding="utf-8") as file:
            file.write(json.dumps(payload, default=str) + "\n")
    except Exception:
        pass
# endregion


class PositionedCompany(BaseModel):
    symbol: str
    rationale: str = ""
    exposure: str = ""
    vs_peers: str = ""


class ThemeCluster(BaseModel):
    title: str
    representative_headlines: list[str] = Field(default_factory=list)
    urls: list[str] = Field(default_factory=list)
    unique_domains: list[str] = Field(default_factory=list)
    headline_count: int = Field(default=0, ge=0)


class SourceProvenance(BaseModel):
    domains: list[str] = Field(default_factory=list)
    credible_domains: list[str] = Field(default_factory=list)
    total_sources: int = Field(default=0, ge=0)
    multi_domain_confirmed: bool = False


class ScanIdea(BaseModel):
    theme_title: str = ""
    catalyst_event: str
    catalyst_window: str
    industry_impact: str
    second_order_industry: str
    best_positioned_companies: list[PositionedCompany] = Field(default_factory=list)
    catalyst_probability: int = Field(ge=1, le=10)
    catalyst_probability_justification: str = ""
    market_implied_probability: int = Field(ge=1, le=10)
    mispricing_gap: int = Field(ge=-10, le=10)
    mispricing_score: int = Field(ge=1, le=10)
    mispricing_score_justification: str = ""
    priced_in_score: int = Field(ge=1, le=10)
    priced_in_score_justification: str = ""
    news_saturation_count: int = Field(ge=0, default=0)
    crowding_score: int = Field(ge=1, le=10)
    crowding_reasoning: str
    strategy_fit_score: int = Field(ge=1, le=10, default=5)
    strategy_fit_justification: str = ""
    source_quality_score: int = Field(ge=1, le=10, default=5)
    source_quality_justification: str = ""
    total_opportunity_score: int = Field(ge=1, le=10)
    confidence_label: str = "High confidence"
    catalyst_window_start_date: str | None = None
    catalyst_window_end_date: str | None = None
    next_milestones: list[str] = Field(default_factory=list)
    confirmation_signals: list[str] = Field(default_factory=list)
    invalidation_signals: list[str] = Field(default_factory=list)
    end_of_line_risk: bool = False
    end_of_line_reason: str = ""
    reasoning_summary: str
    risks: str
    sources: list[str] = Field(default_factory=list)
    evidence_context: dict[str, Any] | None = None
    source_provenance: SourceProvenance | None = None


class ScanResponse(BaseModel):
    ideas: list[ScanIdea]
    themes: list[ThemeCluster] = Field(default_factory=list)
    rss_items_fetched: int = 0
    rss_sources_used: int = 0
    rss_errors: list[str] = Field(default_factory=list)
    parse_ok: bool = True
    raw_output: str | None = None
    rss_headlines_preview: list[str] = Field(default_factory=list)


def _to_int(value: Any, default: int, minimum: int, maximum: int) -> int:
    try:
        n = int(value)
    except (TypeError, ValueError):
        n = default
    return max(minimum, min(maximum, n))


def _build_companies(raw_companies: Any, raw_tickers: Any) -> list[PositionedCompany]:
    companies: list[PositionedCompany] = []

    def append_company(item: Any) -> None:
        if isinstance(item, dict):
            symbol = str(item.get("symbol", "")).strip().upper()
            rationale = str(item.get("rationale", "")).strip()
            exposure = str(item.get("exposure", "")).strip()
            vs_peers = str(item.get("vs_peers", "")).strip()
        else:
            symbol = str(item).strip().upper()
            rationale = ""
            exposure = ""
            vs_peers = ""
        if symbol:
            companies.append(
                PositionedCompany(
                    symbol=symbol,
                    rationale=rationale,
                    exposure=exposure,
                    vs_peers=vs_peers,
                )
            )

    if isinstance(raw_companies, list):
        for c in raw_companies:
            append_company(c)

    if not companies and isinstance(raw_tickers, list):
        for t in raw_tickers:
            append_company(t)

    return companies[:6]


def _count_real_sources(sources: list[str]) -> int:
    return sum(1 for source in sources if str(source).strip().lower().startswith(("http://", "https://")))


def _low_confidence_label(sources: list[str]) -> str:
    return "Low confidence" if _count_real_sources(sources) < 2 else "High confidence"


def _parse_iso_date(value: Any) -> str | None:
    if not value:
        return None
    if isinstance(value, date):
        return value.isoformat()
    s = str(value).strip()
    try:
        parsed = date.fromisoformat(s)
        return parsed.isoformat()
    except ValueError:
        return None


def _to_str_list(value: Any, max_items: int) -> list[str]:
    if not isinstance(value, list):
        return []
    out: list[str] = []
    for item in value:
        s = str(item).strip()
        if s:
            out.append(s)
        if len(out) >= max_items:
            break
    return out


def _is_past_window_text(window_text: str) -> bool:
    text = (window_text or "").strip().lower()
    if not text:
        return False
    year_match = re.search(r"(20\d{2})", text)
    if not year_match:
        return False
    yr = int(year_match.group(1))
    today = date.today()
    if yr < today.year:
        return True
    if yr > today.year:
        return False
    q_match = re.search(r"q([1-4])", text)
    if not q_match:
        return False
    q = int(q_match.group(1))
    current_q = ((today.month - 1) // 3) + 1
    return q < current_q


def parse_and_validate_scan_output(raw: dict[str, Any] | None) -> list[ScanIdea]:
    """Parse scanner JSON output. Backward compatible with legacy scan shape."""
    from api.services.guardrails import validate_scan_idea

    if not isinstance(raw, dict):
        raise ValueError("Expected JSON object with 'ideas' array")

    ideas_raw = raw.get("ideas", [])
    if not isinstance(ideas_raw, list):
        raise ValueError("Expected 'ideas' array in response")

    result: list[ScanIdea] = []
    non_dict_items = 0
    dropped_empty_event = 0
    parse_summaries: list[dict[str, Any]] = []
    for item in ideas_raw[:5]:
        if not isinstance(item, dict):
            non_dict_items += 1
            continue

        sanitized = validate_scan_idea(item)
        raw_companies_value = sanitized.get("best_positioned_companies")
        raw_tickers_value = sanitized.get("tickers")
        raw_companies_count = len(raw_companies_value) if isinstance(raw_companies_value, list) else 0
        raw_tickers_count = len(raw_tickers_value) if isinstance(raw_tickers_value, list) else 0
        companies = _build_companies(
            sanitized.get("best_positioned_companies"),
            sanitized.get("tickers"),
        )

        raw_sources = sanitized.get("sources")
        if isinstance(raw_sources, list):
            sources = [str(s).strip() for s in raw_sources if str(s).strip()]
        else:
            sources = ["No sources available"]
        if not sources:
            sources = ["No sources available"]

        catalyst_probability = _to_int(
            sanitized.get("catalyst_probability", sanitized.get("catalyst_prob", 5)),
            default=5,
            minimum=1,
            maximum=10,
        )
        market_implied_probability = _to_int(
            sanitized.get("market_implied_probability", 5),
            default=5,
            minimum=1,
            maximum=10,
        )

        if "mispricing_gap" in sanitized:
            mispricing_gap = _to_int(sanitized.get("mispricing_gap"), default=0, minimum=-10, maximum=10)
        else:
            legacy_mispricing = _to_int(sanitized.get("mispricing", 5), default=5, minimum=1, maximum=10)
            mispricing_gap = legacy_mispricing - market_implied_probability

        mispricing_score = _to_int(
            sanitized.get("mispricing_score", sanitized.get("mispricing", 5)),
            default=5,
            minimum=1,
            maximum=10,
        )
        crowding_score = _to_int(sanitized.get("crowding_score", 5), default=5, minimum=1, maximum=10)
        priced_in_score = _to_int(
            sanitized.get("priced_in_score", crowding_score),
            default=crowding_score,
            minimum=1,
            maximum=10,
        )
        news_saturation_count = max(0, int(sanitized.get("news_saturation_count", _count_real_sources(sources))))

        base_total = _to_int(
            sanitized.get("total_opportunity_score", sanitized.get("total", 5)),
            default=5,
            minimum=1,
            maximum=10,
        )
        adjusted_total = max(
            1,
            min(
                10,
                round((base_total * 0.5) + (mispricing_score * 0.3) + ((11 - priced_in_score) * 0.2)),
            ),
        )

        start_date = _parse_iso_date(sanitized.get("catalyst_window_start_date"))
        end_date = _parse_iso_date(sanitized.get("catalyst_window_end_date"))
        confidence_label = _low_confidence_label(sources)
        if sanitized.get("confidence_label"):
            confidence_label = str(sanitized.get("confidence_label")).strip()

        if (sanitized.get("catalyst_window_start_date") and start_date is None) or (
            sanitized.get("catalyst_window_end_date") and end_date is None
        ):
            confidence_label = "Low confidence (invalid date format)"

        if end_date is not None and date.fromisoformat(end_date) < date.today():
            adjusted_total = min(adjusted_total, 3)
            confidence_label = "Low confidence (past catalyst)"
        elif _is_past_window_text(str(sanitized.get("catalyst_window", ""))):
            adjusted_total = min(adjusted_total, 3)
            confidence_label = "Low confidence (past catalyst)"

        provenance_value = sanitized.get("source_provenance")
        source_provenance = None
        if isinstance(provenance_value, dict):
            try:
                source_provenance = SourceProvenance.model_validate(provenance_value)
            except Exception:
                source_provenance = None

        evidence_context = sanitized.get("evidence_context")
        if not isinstance(evidence_context, dict):
            evidence_context = None

        idea = ScanIdea(
            theme_title=str(sanitized.get("theme_title", "")).strip(),
            catalyst_event=str(sanitized.get("catalyst_event", sanitized.get("primary_catalyst", ""))).strip(),
            catalyst_window=str(sanitized.get("catalyst_window", "")).strip(),
            industry_impact=str(sanitized.get("industry_impact", "")).strip(),
            second_order_industry=str(sanitized.get("second_order_industry", "")).strip(),
            best_positioned_companies=companies,
            catalyst_probability=catalyst_probability,
            catalyst_probability_justification=str(sanitized.get("catalyst_probability_justification", "")).strip(),
            market_implied_probability=market_implied_probability,
            mispricing_gap=mispricing_gap,
            mispricing_score=mispricing_score,
            mispricing_score_justification=str(sanitized.get("mispricing_score_justification", "")).strip(),
            priced_in_score=priced_in_score,
            priced_in_score_justification=str(sanitized.get("priced_in_score_justification", "")).strip(),
            news_saturation_count=news_saturation_count,
            crowding_score=crowding_score,
            crowding_reasoning=str(
                sanitized.get(
                    "crowding_reasoning",
                    "Based on related headline volume and recency momentum.",
                )
            ).strip(),
            strategy_fit_score=_to_int(sanitized.get("strategy_fit_score", 5), default=5, minimum=1, maximum=10),
            strategy_fit_justification=str(sanitized.get("strategy_fit_justification", "")).strip(),
            source_quality_score=_to_int(sanitized.get("source_quality_score", 5), default=5, minimum=1, maximum=10),
            source_quality_justification=str(sanitized.get("source_quality_justification", "")).strip(),
            total_opportunity_score=adjusted_total,
            confidence_label=confidence_label,
            catalyst_window_start_date=start_date,
            catalyst_window_end_date=end_date,
            next_milestones=_to_str_list(sanitized.get("next_milestones"), max_items=3),
            confirmation_signals=_to_str_list(sanitized.get("confirmation_signals"), max_items=6),
            invalidation_signals=_to_str_list(sanitized.get("invalidation_signals"), max_items=6),
            end_of_line_risk=bool(sanitized.get("end_of_line_risk", False)),
            end_of_line_reason=str(sanitized.get("end_of_line_reason", "")).strip(),
            reasoning_summary=str(sanitized.get("reasoning_summary", sanitized.get("why_plausible", ""))).strip(),
            risks=str(sanitized.get("risks", sanitized.get("risks_invalidation", ""))).strip(),
            sources=sources,
            evidence_context=evidence_context,
            source_provenance=source_provenance,
        )

        parse_summaries.append(
            {
                "theme_title": idea.theme_title,
                "raw_companies_count": raw_companies_count,
                "raw_tickers_count": raw_tickers_count,
                "parsed_companies_count": len(companies),
                "has_event": bool(idea.catalyst_event),
                "next_milestones_count": len(idea.next_milestones),
            }
        )
        if not idea.catalyst_event:
            dropped_empty_event += 1
            continue
        result.append(idea)

    # region agent log
    _debug_log(
        "pre-fix",
        "H8",
        "api/schemas/scan.py:parse_and_validate_scan_output",
        "Schema parse acceptance summary",
        {
            "ideas_raw_total": len(ideas_raw),
            "ideas_raw_considered": min(len(ideas_raw), 5),
            "non_dict_items": non_dict_items,
            "dropped_empty_event": dropped_empty_event,
            "result_count": len(result),
            "summaries": parse_summaries[:5],
        },
    )
    # endregion
    return result
