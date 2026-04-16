import asyncio
import logging
import re
from dataclasses import dataclass, field
from datetime import date
from typing import Any
from urllib.parse import urlparse

from api.prompts.scanner import SCANNER_SYSTEM, build_scanner_user_message
from api.schemas.scan import (
    PositionedCompany,
    ScanIdea,
    SourceProvenance,
    ThemeCluster,
    _debug_log,
    parse_and_validate_scan_output,
)
from api.services.llm_client import chat, extract_json_from_response
from api.services.rss import (
    Theme,
    cluster_headlines,
    compute_headline_momentum,
    count_headline_matches,
    fetch_headlines,
    format_themes_for_prompt,
)

logger = logging.getLogger(__name__)

_VAGUE_MARKERS = (
    "global tensions",
    "policy shift",
    "supply chain disruption",
    "macro uncertainty",
    "geopolitical uncertainty",
    "market volatility",
)

_WEAK_MILESTONE_MARKERS = (
    "monitor",
    "watch",
    "track headlines",
    "stay tuned",
    "tbd",
    "to be determined",
    "unknown",
    "n/a",
)

_PAST_CATALYST_MARKERS = (
    "already happened",
    "already occurred",
    "has happened",
    "completed",
    "concluded",
    "was announced",
    "has been announced",
    "went into effect",
    "entered into force",
)

_FUTURE_CATALYST_MARKERS = (
    "pending",
    "upcoming",
    "expected",
    "scheduled",
    "set to",
    "next",
    "could",
    "may",
    "not happened yet",
)

_HIGH_CREDIBILITY_DOMAINS = (
    "reuters.com",
    "bloomberg.com",
    "wsj.com",
    "ft.com",
    "apnews.com",
    "bbc.com",
    "cnbc.com",
    "defensenews.com",
    "energy.gov",
    "defense.gov",
)

_GENERIC_JUSTIFICATION_MARKERS = (
    "situation remains fluid",
    "various factors",
    "market conditions",
    "subject to uncertainty",
    "depends on many factors",
)


@dataclass
class ScanRunResult:
    ideas: list[ScanIdea] = field(default_factory=list)
    themes: list[ThemeCluster] = field(default_factory=list)
    rss_items_fetched: int = 0
    rss_sources_used: int = 0
    rss_errors: list[str] = field(default_factory=list)
    parse_ok: bool = True
    raw_output: str | None = None
    rss_headlines_preview: list[str] = field(default_factory=list)


def _extract_minimal_ideas(raw_text: str) -> list[ScanIdea]:
    ideas: list[ScanIdea] = []
    if not raw_text:
        return ideas

    matches = re.findall(r'"(?:catalyst_event|primary_catalyst)"\s*:\s*"([^"]+)"', raw_text)
    if not matches:
        for line in raw_text.splitlines():
            stripped = line.strip().lstrip("#").strip()
            if stripped and len(stripped) > 20:
                matches.append(stripped)
            if len(matches) >= 5:
                break

    for event in matches[:5]:
        ideas.append(
            ScanIdea(
                theme_title="",
                catalyst_event=event.strip(),
                catalyst_window="next 1-3 months",
                industry_impact="Needs validation from structured parse.",
                second_order_industry="Needs validation from structured parse.",
                best_positioned_companies=[],
                catalyst_probability=5,
                catalyst_probability_justification="Fallback parse used; validate against actual milestone evidence.",
                market_implied_probability=5,
                mispricing_gap=0,
                mispricing_score=5,
                mispricing_score_justification="Fallback parse used; probability gap was not reliably extracted.",
                priced_in_score=5,
                priced_in_score_justification="Fallback parse used; saturation and momentum evidence unavailable.",
                news_saturation_count=0,
                crowding_score=5,
                crowding_reasoning="Fallback parse used; crowding needs manual verification.",
                total_opportunity_score=3,
                strategy_fit_score=3,
                source_quality_score=1,
                confidence_label="Low confidence (fallback parse)",
                reasoning_summary="Fallback parse extracted event title only.",
                risks="Raw model output parsing failed. Verify manually.",
                sources=["No sources available"],
            )
        )

    if not ideas and raw_text.strip():
        ideas.append(
            ScanIdea(
                theme_title="",
                catalyst_event=raw_text.strip()[:180],
                catalyst_window="next 1-3 months",
                industry_impact="Needs validation from raw model output.",
                second_order_industry="Needs validation from raw model output.",
                best_positioned_companies=[],
                catalyst_probability=5,
                catalyst_probability_justification="Fallback parse used; validate catalyst probability manually.",
                market_implied_probability=5,
                mispricing_gap=0,
                mispricing_score=5,
                mispricing_score_justification="Fallback parse used; mispricing confidence unavailable.",
                priced_in_score=5,
                priced_in_score_justification="Fallback parse used; priced-in signal unavailable.",
                news_saturation_count=0,
                crowding_score=5,
                crowding_reasoning="Fallback parse used; crowding needs manual verification.",
                total_opportunity_score=3,
                strategy_fit_score=3,
                source_quality_score=1,
                confidence_label="Low confidence (fallback parse)",
                reasoning_summary="Fallback parse could not recover structured ideas.",
                risks="Raw model output parsing failed. Verify manually.",
                sources=["No sources available"],
            )
        )
    return ideas


def _clamp01(value: float) -> float:
    return max(0.0, min(1.0, float(value)))


def _factor_label(value: float) -> str:
    if value < 0.34:
        return "low"
    if value < 0.67:
        return "moderate"
    return "high"


def _domain_from_url(url: str) -> str:
    try:
        netloc = urlparse(url).netloc.lower().strip()
    except Exception:
        return ""
    if netloc.startswith("www."):
        netloc = netloc[4:]
    return netloc


def _tokenize(text: str) -> set[str]:
    return {token.lower() for token in re.findall(r"[A-Za-z]{4,}", text or "")}


def _keywords_for_idea(idea: ScanIdea) -> list[str]:
    keywords: set[str] = set()
    for company in idea.best_positioned_companies:
        if company.symbol:
            keywords.add(company.symbol.upper())
    text = f"{idea.theme_title} {idea.catalyst_event} {idea.industry_impact} {idea.second_order_industry}"
    keywords.update(_tokenize(text))
    return [k for k in keywords if k]


def _is_real_url(value: str) -> bool:
    s = str(value).strip().lower()
    return s.startswith("http://") or s.startswith("https://")


def _supporting_urls_for_idea(idea: ScanIdea, headlines: list[dict[str, Any]]) -> list[str]:
    urls: list[str] = []
    seen: set[str] = set()
    for source in idea.sources:
        if _is_real_url(source):
            src = str(source).strip()
            if src not in seen:
                seen.add(src)
                urls.append(src)

    keywords = _keywords_for_idea(idea)
    if keywords:
        lower_keywords = [k.lower() for k in keywords]
        for headline in headlines:
            title = str(headline.get("title", "")).lower()
            if not any(kw in title for kw in lower_keywords):
                continue
            link = str(headline.get("link", "")).strip()
            if _is_real_url(link) and link not in seen:
                seen.add(link)
                urls.append(link)
            if len(urls) >= 8:
                break
    return urls


def _source_provenance(idea: ScanIdea, headlines: list[dict[str, Any]]) -> dict[str, Any]:
    urls = _supporting_urls_for_idea(idea, headlines)
    domains = sorted({_domain_from_url(url) for url in urls if _domain_from_url(url)})
    credible_domains = sorted(
        [
            d
            for d in domains
            if any(d == credible or d.endswith(f".{credible}") for credible in _HIGH_CREDIBILITY_DOMAINS)
        ]
    )
    return {
        "domains": domains,
        "credible_domains": credible_domains,
        "total_sources": len(urls),
        "multi_domain_confirmed": len(domains) >= 2,
        "urls": urls,
    }


def _source_quality_score(provenance: SourceProvenance, recent_7d: int, total_30d: int) -> int:
    independent_domains = len(provenance.domains)
    if independent_domains == 0:
        return 1
    domain_factor = _clamp01(independent_domains / 3.0)
    credibility_hits = len(provenance.credible_domains)
    credibility_factor = _clamp01((credibility_hits / max(independent_domains, 1)) * 0.7 + 0.3)
    recency_factor = _clamp01(recent_7d / max(total_30d, 1)) if total_30d > 0 else 0.5
    score = (0.45 * domain_factor) + (0.35 * credibility_factor) + (0.20 * recency_factor)
    return max(1, min(10, int(round(score * 10))))


def _is_vague_idea(idea: ScanIdea) -> bool:
    text = f"{idea.catalyst_event} {idea.industry_impact} {idea.reasoning_summary}".strip().lower()
    if len(text) < 50:
        return True
    return any(marker in text for marker in _VAGUE_MARKERS)


def _has_clear_pending_milestone(idea: ScanIdea) -> bool:
    milestones = [m.strip() for m in idea.next_milestones if m and m.strip()]
    if not milestones:
        return False
    for milestone in milestones:
        lower = milestone.lower()
        if len(milestone) < 12:
            continue
        if any(marker in lower for marker in _WEAK_MILESTONE_MARKERS):
            continue
        return True
    return False


def _strategy_fit_score(idea: ScanIdea) -> int:
    specificity_factor = 0.25 if _is_vague_idea(idea) else 1.0
    milestone_factor = 1.0 if _has_clear_pending_milestone(idea) else 0.2
    mispricing_factor = _clamp01((max(0, idea.mispricing_gap) / 6.0) * 0.6 + (idea.mispricing_score / 10.0) * 0.4)
    crowding_factor = _clamp01((11 - max(idea.priced_in_score, idea.crowding_score)) / 10.0)
    score = (
        (0.30 * specificity_factor)
        + (0.25 * milestone_factor)
        + (0.30 * mispricing_factor)
        + (0.15 * crowding_factor)
    )
    return max(1, min(10, int(round(score * 10))))


def _compute_end_of_line(related_count: int, momentum_ratio: float, priced_in_score: int) -> tuple[bool, float]:
    saturation_factor = _clamp01(related_count / 10.0)
    momentum_factor = _clamp01(momentum_ratio)
    priced_in_factor = _clamp01(priced_in_score / 10.0)
    eol_score = (0.4 * saturation_factor) + (0.3 * momentum_factor) + (0.3 * priced_in_factor)
    return eol_score >= 0.65, eol_score


def _is_generic_justification(text: str) -> bool:
    clean = (text or "").strip().lower()
    if len(clean) < 18:
        return True
    return any(marker in clean for marker in _GENERIC_JUSTIFICATION_MARKERS)


def _theme_to_schema(theme: Theme) -> ThemeCluster:
    return ThemeCluster(
        title=theme.title,
        representative_headlines=[str(item.get("title", "")).strip() for item in theme.representative_headlines[:6]],
        urls=list(theme.urls),
        unique_domains=list(theme.unique_domains),
        headline_count=theme.headline_count,
    )


def _theme_match_score(idea: ScanIdea, theme: Theme) -> int:
    idea_tokens = _tokenize(f"{idea.catalyst_event} {idea.industry_impact} {idea.second_order_industry}")
    theme_tokens = _tokenize(theme.title)
    for rep in theme.representative_headlines:
        theme_tokens.update(_tokenize(str(rep.get("title", ""))))
    return len(idea_tokens.intersection(theme_tokens))


def _assign_theme_titles(ideas: list[ScanIdea], themes: list[Theme]) -> list[ScanIdea]:
    if not themes:
        return ideas
    known_titles = {theme.title for theme in themes}
    assigned: list[ScanIdea] = []
    for idea in ideas:
        theme_title = (idea.theme_title or "").strip()
        if theme_title in known_titles:
            assigned.append(idea)
            continue
        best_theme = max(themes, key=lambda theme: _theme_match_score(idea, theme), default=themes[0])
        assigned.append(idea.model_copy(update={"theme_title": best_theme.title}))
    return assigned


def _idea_key(idea: ScanIdea) -> tuple[str, str]:
    return ((idea.theme_title or "").strip().lower(), (idea.catalyst_event or "").strip().lower())


def _dedupe_ideas(ideas: list[ScanIdea]) -> list[ScanIdea]:
    seen: set[tuple[str, str]] = set()
    deduped: list[ScanIdea] = []
    for idea in ideas:
        key = _idea_key(idea)
        if not key[1] or key in seen:
            continue
        seen.add(key)
        deduped.append(idea)
    return deduped


async def _generate_single_theme_idea(theme: Theme) -> list[ScanIdea]:
    theme_text = format_themes_for_prompt([theme])
    user_msg = build_scanner_user_message(
        theme_text,
        target_idea_count=1,
        min_companies=4,
        max_companies=6,
    )
    messages = [
        {"role": "system", "content": SCANNER_SYSTEM},
        {"role": "user", "content": user_msg},
    ]
    try:
        response = await chat(messages)
        raw = extract_json_from_response(response)
        ideas = parse_and_validate_scan_output(raw)
        ideas = _assign_theme_titles(ideas, [theme])
        # region agent log
        _debug_log(
            "post-fix",
            "H10",
            "api/services/scanner.py:_generate_single_theme_idea",
            "Single-theme backfill generation result",
            {
                "theme_title": theme.title,
                "ideas_count": len(ideas),
                "companies_count": len(ideas[0].best_positioned_companies) if ideas else 0,
            },
        )
        # endregion
        return ideas[:1]
    except Exception as exc:
        # region agent log
        _debug_log(
            "post-fix",
            "H10",
            "api/services/scanner.py:_generate_single_theme_idea",
            "Single-theme backfill generation failed",
            {"theme_title": theme.title, "error": str(exc)[:200]},
        )
        # endregion
        return []


async def _backfill_ideas_for_theme_coverage(
    ideas: list[ScanIdea],
    themes: list[Theme],
    target_idea_count: int,
) -> list[ScanIdea]:
    if len(ideas) >= target_idea_count or not themes:
        return ideas
    used_titles = {(idea.theme_title or "").strip() for idea in ideas if (idea.theme_title or "").strip()}
    candidate_themes = [theme for theme in themes if theme.title not in used_titles]
    needed = max(0, target_idea_count - len(ideas))
    if needed == 0 or not candidate_themes:
        return ideas
    attempt_themes = candidate_themes[: max(needed * 2, needed)]
    # region agent log
    _debug_log(
        "post-fix",
        "H9",
        "api/services/scanner.py:_backfill_ideas_for_theme_coverage",
        "Backfill theme coverage starting",
        {
            "input_ideas_count": len(ideas),
            "target_idea_count": target_idea_count,
            "needed": needed,
            "candidate_themes": [theme.title for theme in attempt_themes],
        },
    )
    # endregion
    results = await asyncio.gather(
        *[_generate_single_theme_idea(theme) for theme in attempt_themes],
        return_exceptions=True,
    )
    existing_keys = {_idea_key(idea) for idea in ideas}
    additions: list[ScanIdea] = []
    added_keys: set[tuple[str, str]] = set()
    for result in results:
        if isinstance(result, Exception):
            continue
        for idea in result:
            key = _idea_key(idea)
            if key in existing_keys or key in added_keys:
                continue
            additions.append(idea)
            added_keys.add(key)
            if len(additions) >= needed:
                break
        if len(additions) >= needed:
            break
    merged = _dedupe_ideas(ideas + additions)
    # region agent log
    _debug_log(
        "post-fix",
        "H9",
        "api/services/scanner.py:_backfill_ideas_for_theme_coverage",
        "Backfill theme coverage completed",
        {
            "additions_count": len(additions),
            "merged_count": len(merged),
            "added_theme_titles": [idea.theme_title for idea in additions],
        },
    )
    # endregion
    return merged


async def _generate_additional_companies_for_idea(
    idea: ScanIdea,
    needed_count: int,
) -> list[PositionedCompany]:
    if needed_count <= 0:
        return []
    existing_symbols = [
        company.symbol.strip().upper()
        for company in idea.best_positioned_companies
        if company.symbol.strip()
    ]
    system_prompt = (
        "You are a catalyst research assistant. Add only direct-exposure public companies for the given catalyst. "
        "Return valid JSON only with shape: "
        '{"companies":[{"symbol":"...","rationale":"...","exposure":"...","vs_peers":"..."}]}. '
        "Do not include existing symbols."
    )
    user_prompt = (
        f"Theme: {idea.theme_title}\n"
        f"Catalyst event: {idea.catalyst_event}\n"
        f"Industry impact: {idea.industry_impact}\n"
        f"Second-order industry: {idea.second_order_industry}\n"
        f"Existing symbols: {existing_symbols}\n"
        f"Return exactly {needed_count} additional companies not in existing symbols."
    )
    messages = [
        {"role": "system", "content": system_prompt},
        {"role": "user", "content": user_prompt},
    ]
    try:
        response = await chat(messages)
        raw = extract_json_from_response(response)
    except Exception as exc:
        # region agent log
        _debug_log(
            "post-fix",
            "H11",
            "api/services/scanner.py:_generate_additional_companies_for_idea",
            "Additional company generation failed",
            {"theme_title": idea.theme_title, "error": str(exc)[:200]},
        )
        # endregion
        return []
    raw_companies = raw.get("companies", []) if isinstance(raw, dict) else []
    if not isinstance(raw_companies, list):
        raw_companies = []
    added: list[PositionedCompany] = []
    seen_symbols = set(existing_symbols)
    for item in raw_companies:
        if not isinstance(item, dict):
            continue
        symbol = str(item.get("symbol", "")).strip().upper()
        if not symbol or symbol in seen_symbols:
            continue
        seen_symbols.add(symbol)
        added.append(
            PositionedCompany(
                symbol=symbol,
                rationale=str(item.get("rationale", "")).strip(),
                exposure=str(item.get("exposure", "")).strip(),
                vs_peers=str(item.get("vs_peers", "")).strip(),
            )
        )
        if len(added) >= needed_count:
            break
    # region agent log
    _debug_log(
        "post-fix",
        "H11",
        "api/services/scanner.py:_generate_additional_companies_for_idea",
        "Additional company generation result",
        {
            "theme_title": idea.theme_title,
            "requested": needed_count,
            "returned": len(added),
            "symbols": [company.symbol for company in added],
        },
    )
    # endregion
    return added


async def _backfill_underfilled_companies(
    ideas: list[ScanIdea],
    min_companies: int = 4,
    max_companies: int = 6,
) -> list[ScanIdea]:
    if not ideas:
        return ideas
    refreshed = list(ideas)
    expansions = 0
    for idx, idea in enumerate(ideas):
        existing_count = len(idea.best_positioned_companies)
        if existing_count >= min_companies:
            continue
        needed = min(min_companies - existing_count, max_companies - existing_count)
        additions = await _generate_additional_companies_for_idea(idea, needed_count=needed)
        if not additions:
            continue
        merged = list(idea.best_positioned_companies) + additions
        refreshed[idx] = idea.model_copy(update={"best_positioned_companies": merged[:max_companies]})
        expansions += 1
    # region agent log
    _debug_log(
        "post-fix",
        "H11",
        "api/services/scanner.py:_backfill_underfilled_companies",
        "Underfilled company backfill completed",
        {
            "idea_count": len(ideas),
            "min_companies": min_companies,
            "expansions": expansions,
            "companies_after": [len(idea.best_positioned_companies) for idea in refreshed[:8]],
        },
    )
    # endregion
    return refreshed


def _enrich_with_rss_metrics(ideas: list[ScanIdea], headlines: list[dict[str, Any]]) -> list[ScanIdea]:
    enriched: list[ScanIdea] = []
    for idea in ideas:
        keywords = _keywords_for_idea(idea)
        related_count = count_headline_matches(headlines, keywords)
        momentum = compute_headline_momentum(headlines, keywords)
        recent_7d = int(momentum.get("recent_7d", 0))
        total_30d = int(momentum.get("total_30d", momentum.get("total", 0)))
        ratio = float(momentum.get("momentum_ratio", 0.0))

        end_of_line_risk, eol_score = _compute_end_of_line(
            related_count=related_count,
            momentum_ratio=ratio,
            priced_in_score=idea.priced_in_score,
        )
        saturation_factor = _clamp01(related_count / 10.0)
        momentum_factor = _clamp01(ratio)
        priced_in_factor = _clamp01(idea.priced_in_score / 10.0)

        provenance_raw = _source_provenance(idea, headlines)
        provenance = SourceProvenance.model_validate(provenance_raw)
        source_quality_score = _source_quality_score(provenance, recent_7d=recent_7d, total_30d=total_30d)
        strategy_fit_score = _strategy_fit_score(idea)
        has_milestone = _has_clear_pending_milestone(idea)

        milestone_note = "clear pending milestone identified" if has_milestone else "milestone clarity is weak"
        catalyst_probability_justification = idea.catalyst_probability_justification
        if _is_generic_justification(catalyst_probability_justification):
            catalyst_probability_justification = (
                f"Catalyst probability reflects that {milestone_note} and the event remains forward-looking."
            )

        mispricing_score_justification = idea.mispricing_score_justification
        if _is_generic_justification(mispricing_score_justification):
            mispricing_score_justification = (
                f"Mispricing is based on probability gap {idea.mispricing_gap} with saturation "
                f"{related_count} and momentum ratio {ratio:.2f}."
            )

        priced_in_score_justification = idea.priced_in_score_justification
        if _is_generic_justification(priced_in_score_justification):
            priced_in_score_justification = (
                f"Priced-in score uses saturation {related_count}, momentum ratio {ratio:.2f}, "
                f"and crowding evidence across {len(provenance.domains)} domains."
            )

        strategy_fit_justification = idea.strategy_fit_justification
        if _is_generic_justification(strategy_fit_justification):
            strategy_fit_justification = (
                f"Strategy fit balances specificity, {milestone_note}, mispricing gap {idea.mispricing_gap}, "
                f"and crowding pressure from saturation {related_count}."
            )

        source_quality_justification = idea.source_quality_justification
        if _is_generic_justification(source_quality_justification):
            source_quality_justification = (
                f"Source quality is based on {len(provenance.domains)} unique domains with "
                f"{len(provenance.credible_domains)} high-credibility domains."
            )

        end_of_line_reason = (
            f"3-factor end-of-line score={eol_score:.2f} from saturation={saturation_factor:.2f} "
            f"({_factor_label(saturation_factor)}; {related_count} related headlines), "
            f"momentum={momentum_factor:.2f} ({_factor_label(momentum_factor)}; {recent_7d} in last 7d vs "
            f"{total_30d} in last 30d), and priced_in={priced_in_factor:.2f} "
            f"({_factor_label(priced_in_factor)}; priced_in_score {idea.priced_in_score}/10). "
            f"Threshold=0.65 -> end_of_line_risk={end_of_line_risk}."
        )

        evidence_context = {
            "saturation_count": related_count,
            "momentum_ratio": ratio,
            "unique_domains": len(provenance.domains),
            "has_clear_milestone": has_milestone,
        }

        updated = idea.model_copy(
            update={
                "news_saturation_count": related_count,
                "crowding_reasoning": (
                    f"{related_count} related headlines across RSS sources; "
                    f"{recent_7d} in last 7d vs {total_30d} in last 30d (momentum ratio {ratio:.2f})."
                ),
                "end_of_line_risk": end_of_line_risk,
                "end_of_line_reason": end_of_line_reason,
                "source_quality_score": source_quality_score,
                "source_quality_justification": source_quality_justification,
                "strategy_fit_score": strategy_fit_score,
                "strategy_fit_justification": strategy_fit_justification,
                "catalyst_probability_justification": catalyst_probability_justification,
                "mispricing_score_justification": mispricing_score_justification,
                "priced_in_score_justification": priced_in_score_justification,
                "evidence_context": evidence_context,
                "source_provenance": provenance,
                "sources": provenance_raw.get("urls", idea.sources),
            }
        )
        enriched.append(updated)
    return enriched


def _validate_companies(ideas: list[ScanIdea]) -> list[ScanIdea]:
    summaries: list[dict[str, Any]] = []
    for idea in ideas:
        missing_exposure = 0
        missing_vs_peers = 0
        for company in idea.best_positioned_companies:
            if not company.exposure.strip() or not company.vs_peers.strip():
                logger.warning(
                    "Company detail missing exposure or peer comparison",
                    extra={"event": idea.catalyst_event, "symbol": company.symbol},
                )
            if not company.exposure.strip():
                missing_exposure += 1
            if not company.vs_peers.strip():
                missing_vs_peers += 1
        summaries.append(
            {
                "event": idea.catalyst_event[:80],
                "theme_title": idea.theme_title,
                "companies_count": len(idea.best_positioned_companies),
                "missing_exposure": missing_exposure,
                "missing_vs_peers": missing_vs_peers,
            }
        )
    # region agent log
    _debug_log(
        "pre-fix",
        "H4",
        "api/services/scanner.py:_validate_companies",
        "Per-idea company coverage snapshot",
        {"ideas": summaries[:8]},
    )
    # endregion
    return ideas


def _appears_already_happened(idea: ScanIdea) -> bool:
    if idea.catalyst_window_end_date:
        try:
            if date.fromisoformat(idea.catalyst_window_end_date) < date.today():
                return True
        except ValueError:
            pass

    text = f"{idea.catalyst_event} {idea.catalyst_window} {idea.reasoning_summary}".lower()
    if any(marker in text for marker in _PAST_CATALYST_MARKERS):
        return not any(marker in text for marker in _FUTURE_CATALYST_MARKERS)
    return False


def _apply_reject_filter(ideas: list[ScanIdea]) -> list[ScanIdea]:
    """Reject ideas that are vague, lack milestones, or appear already happened."""
    kept: list[ScanIdea] = []
    rejected_vague = 0
    rejected_missing_milestone = 0
    rejected_past = 0
    details: list[dict[str, Any]] = []
    for idea in ideas:
        is_vague = _is_vague_idea(idea)
        has_milestone = _has_clear_pending_milestone(idea)
        already_happened = _appears_already_happened(idea)
        details.append(
            {
                "event": idea.catalyst_event[:80],
                "theme_title": idea.theme_title,
                "is_vague": is_vague,
                "has_milestone": has_milestone,
                "already_happened": already_happened,
                "companies_count": len(idea.best_positioned_companies),
            }
        )
        if is_vague:
            rejected_vague += 1
            continue
        if not has_milestone:
            rejected_missing_milestone += 1
            continue
        if already_happened:
            rejected_past += 1
            continue
        kept.append(idea)
    # region agent log
    _debug_log(
        "pre-fix",
        "H1",
        "api/services/scanner.py:_apply_reject_filter",
        "Reject filter outcomes",
        {
            "input_count": len(ideas),
            "kept_count": len(kept),
            "rejected_vague": rejected_vague,
            "rejected_missing_milestone": rejected_missing_milestone,
            "rejected_past": rejected_past,
            "details": details[:8],
        },
    )
    # endregion
    return kept


async def run_scan(rss_feeds_override: list[str] | None = None) -> ScanRunResult:
    """Run Catalyst Scanner: RSS -> themes -> LLM ideas -> enrich/filter."""
    # region agent log
    _debug_log(
        "pre-fix",
        "H5",
        "api/services/scanner.py:run_scan",
        "Scanner instrumentation active at run entry",
        {"rss_feeds_override_count": len(rss_feeds_override or [])},
    )
    # endregion
    rss_result = fetch_headlines(feed_urls_override=rss_feeds_override)
    themes_raw = cluster_headlines(rss_result.headlines)
    themes_text = format_themes_for_prompt(themes_raw)
    target_idea_count = min(5, len(themes_raw)) if themes_raw else 1
    user_msg = build_scanner_user_message(
        themes_text,
        target_idea_count=target_idea_count,
        min_companies=4,
        max_companies=6,
    )
    # region agent log
    _debug_log(
        "pre-fix",
        "H6",
        "api/services/scanner.py:run_scan",
        "Scanner prompt contract snapshot",
        {
            "themes_count": len(themes_raw),
            "user_prompt_prefix": user_msg[:160],
            "target_idea_count": target_idea_count,
            "contains_exact_clause": "Generate exactly" in user_msg,
            "contains_min_companies_clause": "best_positioned_companies: 4-6 objects" in user_msg,
        },
    )
    # endregion

    messages = [
        {"role": "system", "content": SCANNER_SYSTEM},
        {"role": "user", "content": user_msg},
    ]

    response = await chat(messages)
    parse_ok = True
    raw_output: str | None = None
    try:
        raw = extract_json_from_response(response)
        raw_ideas = raw.get("ideas", []) if isinstance(raw, dict) else []
        # region agent log
        _debug_log(
            "pre-fix",
            "H7",
            "api/services/scanner.py:run_scan",
            "Raw extracted JSON ideas snapshot",
            {
                "raw_is_dict": isinstance(raw, dict),
                "raw_ideas_count": len(raw_ideas) if isinstance(raw_ideas, list) else -1,
                "raw_ideas_preview": [
                    {
                        "theme_title": str(item.get("theme_title", ""))[:60] if isinstance(item, dict) else "",
                        "has_catalyst_event": bool(str(item.get("catalyst_event", "")).strip()) if isinstance(item, dict) else False,
                        "has_primary_catalyst": bool(str(item.get("primary_catalyst", "")).strip()) if isinstance(item, dict) else False,
                        "raw_companies_count": len(item.get("best_positioned_companies", []))
                        if isinstance(item, dict) and isinstance(item.get("best_positioned_companies"), list)
                        else 0,
                        "raw_tickers_count": len(item.get("tickers", []))
                        if isinstance(item, dict) and isinstance(item.get("tickers"), list)
                        else 0,
                    }
                    for item in (raw_ideas[:5] if isinstance(raw_ideas, list) else [])
                ],
            },
        )
        # endregion
        ideas = parse_and_validate_scan_output(raw)
    except Exception:
        parse_ok = False
        raw_output = response
        ideas = _extract_minimal_ideas(response)
    # region agent log
    _debug_log(
        "pre-fix",
        "H2",
        "api/services/scanner.py:run_scan",
        "Post-parse scanner snapshot",
        {
            "parse_ok": parse_ok,
            "parsed_ideas_count": len(ideas),
            "rss_items_fetched": rss_result.items_fetched,
            "rss_sources_used": rss_result.sources_used,
            "themes_count": len(themes_raw),
            "themes_preview": [
                {"title": theme.title, "headline_count": theme.headline_count}
                for theme in themes_raw[:8]
            ],
        },
    )
    # endregion

    ideas = _assign_theme_titles(ideas, themes_raw)
    ideas = await _backfill_ideas_for_theme_coverage(ideas, themes_raw, target_idea_count=target_idea_count)
    ideas = await _backfill_underfilled_companies(ideas, min_companies=4, max_companies=6)
    ideas = _assign_theme_titles(ideas, themes_raw)
    ideas = _enrich_with_rss_metrics(ideas, rss_result.headlines)
    ideas = _validate_companies(ideas)
    ideas = _apply_reject_filter(ideas)

    if rss_result.items_fetched == 0:
        ideas = [
            idea.model_copy(
                update={
                    "confidence_label": "Low confidence (no live sources)",
                    "total_opportunity_score": min(idea.total_opportunity_score, 5),
                }
            )
            for idea in ideas
        ]

    if not ideas and response:
        parse_ok = False
        raw_output = response
        ideas = _extract_minimal_ideas(response)
        ideas = _assign_theme_titles(ideas, themes_raw)
        ideas = _enrich_with_rss_metrics(ideas, rss_result.headlines)
        ideas = _validate_companies(ideas)
    # region agent log
    _debug_log(
        "pre-fix",
        "H3",
        "api/services/scanner.py:run_scan",
        "Final scan output snapshot",
        {
            "final_ideas_count": len(ideas),
            "companies_per_idea": [
                {
                    "event": idea.catalyst_event[:80],
                    "theme_title": idea.theme_title,
                    "companies_count": len(idea.best_positioned_companies),
                    "next_milestones_count": len(idea.next_milestones),
                }
                for idea in ideas[:8]
            ],
            "parse_ok": parse_ok,
        },
    )
    # endregion

    return ScanRunResult(
        ideas=ideas,
        themes=[_theme_to_schema(theme) for theme in themes_raw],
        rss_items_fetched=rss_result.items_fetched,
        rss_sources_used=rss_result.sources_used,
        rss_errors=rss_result.errors,
        parse_ok=parse_ok,
        raw_output=raw_output,
        rss_headlines_preview=[str(h.get("title", "")) for h in rss_result.headlines[:5]],
    )
