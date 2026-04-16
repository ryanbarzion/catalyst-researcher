import json
import os
from pathlib import Path
from typing import Any

import requests
import streamlit as st
from dotenv import load_dotenv

load_dotenv(Path(__file__).resolve().parents[1] / ".env")

API_BASE_URL = os.getenv("API_BASE_URL", "http://localhost:8001")
CSS_PATH = Path(__file__).with_name("style.css")


def api_get(path: str, **kwargs):
    url = f"{API_BASE_URL.rstrip('/')}{path}"
    return requests.get(url, timeout=60, **kwargs)


def api_post(path: str, json_data: dict | None = None, **kwargs):
    url = f"{API_BASE_URL.rstrip('/')}{path}"
    return requests.post(url, json=json_data or {}, timeout=120, **kwargs)


def api_delete(path: str, **kwargs):
    url = f"{API_BASE_URL.rstrip('/')}{path}"
    return requests.delete(url, timeout=120, **kwargs)


def _load_css() -> None:
    if CSS_PATH.exists():
        st.markdown(f"<style>{CSS_PATH.read_text(encoding='utf-8')}</style>", unsafe_allow_html=True)


def _init_session_state() -> None:
    defaults = {
        "page": "Watchlist",
        "nav_page": "Watchlist",
        "nav_intent": None,
        "selected_idea_id": None,
        "scan_payload": {},
        "future_catalysts_payload": {},
        "future_catalysts_stocks_cache": {},
    }
    for key, value in defaults.items():
        if key not in st.session_state:
            st.session_state[key] = value


def _set_page(page: str) -> None:
    st.session_state.page = page
    st.session_state.nav_intent = page


def _sync_navigation(nav_options: list[str]) -> None:
    if st.session_state.get("nav_intent") in nav_options:
        st.session_state.nav_page = st.session_state["nav_intent"]
        st.session_state.page = st.session_state["nav_intent"]
        st.session_state.nav_intent = None
        return
    if st.session_state.get("nav_page") not in nav_options:
        st.session_state.nav_page = "Watchlist"
    st.session_state.page = st.session_state.get("nav_page", "Watchlist")


def _safe_json_sources(sources: list[str] | Any) -> str:
    if isinstance(sources, list):
        cleaned = [str(s).strip() for s in sources if str(s).strip()]
        if cleaned:
            return json.dumps(cleaned)
    return "No sources available"


def _safe_json_list(value: Any, max_items: int | None = None) -> str | None:
    if not isinstance(value, list):
        return None
    items = [str(v).strip() for v in value if str(v).strip()]
    if max_items is not None:
        items = items[:max_items]
    return json.dumps(items)


def _is_real_url(value: str) -> bool:
    return str(value).strip().lower().startswith(("http://", "https://"))


def _score_band(value: int) -> str:
    if value <= 3:
        return "low"
    if value <= 6:
        return "moderate"
    return "high"


def _build_idea_payload_from_scan(idea: dict[str, Any], company: dict[str, Any]) -> dict[str, Any]:
    ticker = str(company.get("symbol", "")).upper().strip()
    rationale = str(company.get("rationale", "")).strip()

    catalyst_event = str(idea.get("catalyst_event", "")).strip()
    catalyst_window = str(idea.get("catalyst_window", "")).strip() or "next 1-3 months"
    industry_impact = str(idea.get("industry_impact", "")).strip()
    second_order = str(idea.get("second_order_industry", "")).strip()
    reasoning = str(idea.get("reasoning_summary", "")).strip()

    catalyst_prob = int(idea.get("catalyst_probability", 5) or 5)
    mispricing_score = int(idea.get("mispricing_score", 5) or 5)
    total_score = int(idea.get("total_opportunity_score", 5) or 5)
    priced_in_score = int(idea.get("priced_in_score", 5) or 5)
    strategy_fit_score = int(idea.get("strategy_fit_score", 5) or 5)
    source_quality_score = int(idea.get("source_quality_score", 5) or 5)
    news_saturation_count = int(idea.get("news_saturation_count", 0) or 0)
    crowding_reasoning = str(idea.get("crowding_reasoning", "")).strip()
    confidence_label = str(idea.get("confidence_label", "")).strip()
    theme_title = str(idea.get("theme_title", "")).strip()

    notes = "\n".join(
        [
            f"Confidence: {confidence_label or 'n/a'}",
            f"Theme: {theme_title or 'n/a'}",
            f"Company rationale: {rationale or 'n/a'}",
        ]
    )

    return {
        "ticker": ticker,
        "company": ticker,
        "industry": second_order or industry_impact,
        "catalyst_theme": theme_title or catalyst_event[:120] or f"Catalyst for {ticker}",
        "catalyst_summary": catalyst_event,
        "catalyst_window": catalyst_window,
        "why_benefits": rationale or reasoning,
        "valuation_notes": f"Industry impact: {industry_impact}",
        "mispricing_notes": (
            f"Estimated catalyst probability={catalyst_prob}/10; "
            f"market-implied={idea.get('market_implied_probability', 5)}/10; "
            f"gap={idea.get('mispricing_gap', 0)}; priced-in score={priced_in_score}/10."
        ),
        "risks_invalidation": str(idea.get("risks", "")).strip(),
        "sources": _safe_json_sources(idea.get("sources", [])),
        "catalyst_prob": max(1, min(10, catalyst_prob)),
        "mispricing": max(1, min(10, mispricing_score)),
        "quality": max(1, min(10, int((catalyst_prob + mispricing_score) / 2))),
        "valuation": max(1, min(10, int((mispricing_score + (11 - priced_in_score)) / 2))),
        "total": max(1, min(10, total_score)),
        "status": "Monitoring",
        "priced_in_score": max(1, min(10, priced_in_score)),
        "strategy_fit_score": max(1, min(10, strategy_fit_score)),
        "source_quality_score": max(1, min(10, source_quality_score)),
        "news_saturation_count": max(0, news_saturation_count),
        "crowding_reasoning": crowding_reasoning,
        "notes": notes,
        "hypothesis": reasoning,
        "thesis_last_updated_at": None,
        "catalyst_window_start_date": idea.get("catalyst_window_start_date"),
        "catalyst_window_end_date": idea.get("catalyst_window_end_date"),
        "catalyst_status": "Monitoring",
        "tags": "",
        "next_milestones": _safe_json_list(idea.get("next_milestones", []), max_items=3),
        "confirmation_signals": _safe_json_list(idea.get("confirmation_signals", []), max_items=6),
        "invalidation_signals": _safe_json_list(idea.get("invalidation_signals", []), max_items=6),
        "end_of_line_risk": bool(idea.get("end_of_line_risk", False)),
        "end_of_line_reason": str(idea.get("end_of_line_reason", "")).strip(),
    }


def _build_idea_payload_from_future_catalyst(
    prediction: dict[str, Any],
    stock: dict[str, Any],
) -> dict[str, Any]:
    ticker = str(stock.get("symbol", "")).upper().strip()
    rationale = str(stock.get("rationale", "")).strip()
    exposure = str(stock.get("exposure", "")).strip()

    catalyst_title = str(prediction.get("catalyst_title", "")).strip()
    catalyst_description = str(prediction.get("catalyst_description", "")).strip()
    probability_pct = int(prediction.get("probability_pct", 50) or 50)
    probability_reasoning = str(prediction.get("probability_reasoning", "")).strip()
    time_horizon = str(prediction.get("time_horizon", "6-12 months")).strip()

    notes = "\n".join(
        [
            f"Future catalyst prediction: {catalyst_title}",
            f"Probability: {probability_pct}%",
            f"Company rationale: {rationale or 'n/a'}",
        ]
    )

    return {
        "ticker": ticker,
        "company": ticker,
        "industry": exposure or "To be researched",
        "catalyst_theme": catalyst_title or f"Future catalyst for {ticker}",
        "catalyst_summary": catalyst_description,
        "catalyst_window": time_horizon,
        "why_benefits": rationale,
        "valuation_notes": f"Predicted catalyst probability {probability_pct}%. {probability_reasoning[:200]}",
        "mispricing_notes": f"Future catalyst (not yet in news). Probability {probability_pct}%.",
        "risks_invalidation": "Future catalyst; validate with research.",
        "sources": "[]",
        "catalyst_prob": max(1, min(10, (probability_pct + 9) // 10)),
        "mispricing": 6,
        "quality": 5,
        "valuation": 5,
        "total": 6,
        "status": "Monitoring",
        "priced_in_score": 3,
        "strategy_fit_score": 6,
        "source_quality_score": 5,
        "news_saturation_count": 0,
        "crowding_reasoning": "Future catalyst; low news saturation.",
        "notes": notes,
        "hypothesis": rationale or catalyst_description,
        "thesis_last_updated_at": None,
        "catalyst_window_start_date": None,
        "catalyst_window_end_date": None,
        "catalyst_status": "Monitoring",
        "tags": "future-catalyst",
        "next_milestones": "[]",
        "confirmation_signals": _safe_json_list(prediction.get("confirmation_signals", []), max_items=6),
        "invalidation_signals": _safe_json_list(prediction.get("invalidation_signals", []), max_items=6),
        "end_of_line_risk": False,
        "end_of_line_reason": "",
    }


def _create_watchlist_idea(idea: dict[str, Any], company: dict[str, Any]) -> tuple[int | None, str | None]:
    payload = _build_idea_payload_from_scan(idea, company)
    if not payload["ticker"]:
        return None, "Ticker is missing for selected company."

    r = api_post("/ideas", json_data=payload)
    if r.status_code != 200:
        return None, f"Failed to create idea: {r.text}"
    return r.json().get("id"), None


def _create_watchlist_idea_from_future_catalyst(
    prediction: dict[str, Any],
    stock: dict[str, Any],
) -> tuple[int | None, str | None]:
    payload = _build_idea_payload_from_future_catalyst(prediction, stock)
    if not payload["ticker"]:
        return None, "Ticker is missing for selected company."

    r = api_post("/ideas", json_data=payload)
    if r.status_code != 200:
        return None, f"Failed to create idea: {r.text}"
    return r.json().get("id"), None


def _theme_lookup(payload: dict[str, Any]) -> dict[str, dict[str, Any]]:
    themes = payload.get("themes", [])
    if not isinstance(themes, list):
        return {}
    lookup: dict[str, dict[str, Any]] = {}
    for item in themes:
        if not isinstance(item, dict):
            continue
        title = str(item.get("title", "")).strip()
        if title:
            lookup[title] = item
    return lookup


def _render_score_analysis(idea: dict[str, Any]) -> None:
    evidence = idea.get("evidence_context", {}) if isinstance(idea.get("evidence_context"), dict) else {}
    saturation = evidence.get("saturation_count", idea.get("news_saturation_count", 0))
    momentum = evidence.get("momentum_ratio", 0.0)
    domains = evidence.get("unique_domains", 0)
    milestone = bool(evidence.get("has_clear_milestone", False))
    milestone_note = "clear" if milestone else "weak/unclear"

    strategy_justification = str(idea.get("strategy_fit_justification", "")).strip()
    source_quality_justification = str(idea.get("source_quality_justification", "")).strip()
    if not strategy_justification:
        strategy_justification = (
            f"Derived from milestone clarity ({milestone_note}), mispricing gap {idea.get('mispricing_gap', 0)}, "
            f"and crowding profile (saturation {saturation}, momentum {momentum})."
        )
    if not source_quality_justification:
        source_quality_justification = f"Derived from {domains} unique source domains and source credibility mix."

    rows = [
        (
            "Catalyst probability",
            f"{idea.get('catalyst_probability', 0)}/10 ({_score_band(int(idea.get('catalyst_probability', 0) or 0))})",
            str(idea.get("catalyst_probability_justification", "")).strip() or "No evidence sentence provided.",
        ),
        (
            "Mispricing score",
            f"{idea.get('mispricing_score', 0)}/10 ({_score_band(int(idea.get('mispricing_score', 0) or 0))})",
            str(idea.get("mispricing_score_justification", "")).strip() or "No evidence sentence provided.",
        ),
        (
            "Priced-in score",
            f"{idea.get('priced_in_score', 0)}/10 ({_score_band(int(idea.get('priced_in_score', 0) or 0))})",
            str(idea.get("priced_in_score_justification", "")).strip() or "No evidence sentence provided.",
        ),
        (
            "Strategy fit",
            f"{idea.get('strategy_fit_score', 0)}/10 ({_score_band(int(idea.get('strategy_fit_score', 0) or 0))})",
            strategy_justification,
        ),
        (
            "Source quality",
            f"{idea.get('source_quality_score', 0)}/10 ({_score_band(int(idea.get('source_quality_score', 0) or 0))})",
            source_quality_justification,
        ),
        (
            "End-of-line risk",
            str(bool(idea.get("end_of_line_risk", False))),
            str(idea.get("end_of_line_reason", "")).strip() or "No end-of-line evidence sentence provided.",
        ),
    ]
    table = "| Metric | Value | Evidence |\n|---|---|---|\n"
    for metric, value, evidence_text in rows:
        clean_evidence = evidence_text.replace("|", "\\|")
        table += f"| {metric} | {value} | {clean_evidence} |\n"
    st.markdown(table)


def _render_sources(idea: dict[str, Any], theme_lookup: dict[str, dict[str, Any]]) -> None:
    provenance = idea.get("source_provenance", {}) if isinstance(idea.get("source_provenance"), dict) else {}
    domains = provenance.get("domains", []) if isinstance(provenance.get("domains"), list) else []
    credible_domains = set(provenance.get("credible_domains", [])) if isinstance(provenance.get("credible_domains"), list) else set()
    total_sources = int(provenance.get("total_sources", 0) or 0)
    multi_domain = bool(provenance.get("multi_domain_confirmed", False))

    raw_sources = idea.get("sources", [])
    source_urls = [str(s).strip() for s in raw_sources if _is_real_url(str(s))]

    theme_title = str(idea.get("theme_title", "")).strip()
    theme = theme_lookup.get(theme_title, {})
    supporting_headlines = theme.get("representative_headlines", []) if isinstance(theme.get("representative_headlines"), list) else []

    with st.expander("Sources", expanded=False):
        st.markdown(
            f"- Total source URLs: `{total_sources}`\n"
            f"- Multi-domain confirmation: `{multi_domain}`"
        )
        if domains:
            st.markdown("**Domains**")
            for domain in domains:
                badge = "credible" if domain in credible_domains else "standard"
                st.markdown(f"- `{domain}` ({badge})")

        if source_urls:
            st.markdown("**Source URLs**")
            for url in source_urls:
                st.markdown(f"- [{url}]({url})")

        if supporting_headlines:
            st.markdown("**Headline provenance**")
            for headline in supporting_headlines[:6]:
                st.markdown(f"- {headline}")


def _run_deep_research_from_scan(
    idea: dict[str, Any],
    company: dict[str, Any],
    theme_lookup: dict[str, dict[str, Any]],
    title: str,
) -> None:
    symbol = str(company.get("symbol", "")).upper().strip()
    idea_id, err = _create_watchlist_idea(idea, company)
    if err:
        st.error(err)
        return

    theme_title = str(idea.get("theme_title", "")).strip()
    theme = theme_lookup.get(theme_title, {})
    theme_headlines = theme.get("representative_headlines", []) if isinstance(theme.get("representative_headlines"), list) else []

    catalyst_context = f"{title}. {idea.get('reasoning_summary', '')}"
    payload = {
        "ticker": symbol,
        "catalyst_context": catalyst_context,
        "idea_id": idea_id,
        "hypothesis": str(idea.get("reasoning_summary", "")).strip(),
        "sources": idea.get("sources", []) if isinstance(idea.get("sources", []), list) else [],
        "theme_title": theme_title,
        "theme_headlines": [str(h).strip() for h in theme_headlines if str(h).strip()],
    }
    r = api_post("/research", json_data=payload)
    if r.status_code == 200:
        st.session_state.selected_idea_id = idea_id
        _set_page("Deep Research")
        st.rerun()
        return
    st.error(f"Research failed: {r.text}")


def render_catalyst_scanner() -> None:
    st.markdown("<div class='cr-section-title'>Catalyst Scanner</div>", unsafe_allow_html=True)
    st.caption("Discover catalyst-driven opportunities with theme clustering, crowding checks, and source provenance.")

    c1, c2 = st.columns([1, 4])
    if c1.button("Run Scan", type="primary", use_container_width=True):
        with st.spinner("Scanning RSS themes and generating ideas..."):
            r = api_post("/scan")
            if r.status_code == 200:
                st.session_state.scan_payload = r.json()
            else:
                st.error(f"Scan failed: {r.text}")

    payload = st.session_state.get("scan_payload", {}) or {}
    ideas = payload.get("ideas", [])
    if not ideas:
        st.info("No scan results yet. Click Run Scan to discover opportunities.")
        return

    st.info(f"RSS fetched: {payload.get('rss_items_fetched', 0)} items from {payload.get('rss_sources_used', 0)} feeds")
    if payload.get("rss_errors"):
        with st.expander("RSS Errors", expanded=False):
            for err in payload.get("rss_errors", []):
                st.markdown(f"- {err}")
    if payload.get("parse_ok") is False:
        st.warning("Parse fallback was used for at least one idea.")
        with st.expander("Raw model output", expanded=False):
            st.code(payload.get("raw_output", ""))

    theme_lookup = _theme_lookup(payload)
    with st.expander("Themes Discovered", expanded=True):
        themes = payload.get("themes", [])
        if not themes:
            st.caption("No themes returned.")
        for idx, theme in enumerate(themes, start=1):
            title = str(theme.get("title", "")).strip()
            count = int(theme.get("headline_count", 0) or 0)
            domains = theme.get("unique_domains", []) if isinstance(theme.get("unique_domains"), list) else []
            st.markdown(f"**{idx}. {title}**")
            st.caption(f"{count} headlines | domains: {', '.join(domains) if domains else 'n/a'}")
            reps = theme.get("representative_headlines", []) if isinstance(theme.get("representative_headlines"), list) else []
            for rep in reps[:6]:
                st.markdown(f"- {rep}")

    for idx, idea in enumerate(ideas, start=1):
        with st.container(border=True):
            title = str(idea.get("catalyst_event", "")).strip() or "Untitled catalyst"
            confidence = str(idea.get("confidence_label", "High confidence")).strip()
            theme_title = str(idea.get("theme_title", "")).strip()
            st.markdown(f"### #{idx} {title}")
            st.caption(f"Theme: {theme_title or 'Unassigned'} | Confidence: {confidence}")
            st.markdown(f"**Industry impact:** {idea.get('industry_impact', '')}")
            st.markdown(f"**Second-order industry:** {idea.get('second_order_industry', '')}")

            m1, m2, m3, m4, m5, m6 = st.columns(6)
            m1.metric("Catalyst", int(idea.get("catalyst_probability", 0) or 0))
            m2.metric("Market Implied", int(idea.get("market_implied_probability", 0) or 0))
            m3.metric("Mispricing", int(idea.get("mispricing_score", 0) or 0))
            m4.metric("Priced-In", int(idea.get("priced_in_score", 0) or 0))
            m5.metric("Strategy Fit", int(idea.get("strategy_fit_score", 0) or 0))
            m6.metric("Source Quality", int(idea.get("source_quality_score", 0) or 0))
            st.caption(
                f"Total opportunity: {idea.get('total_opportunity_score', 0)}/10 | "
                f"News saturation: {idea.get('news_saturation_count', 0)}"
            )

            with st.expander("Score analysis", expanded=True):
                _render_score_analysis(idea)

            st.markdown(f"**Reasoning chain:** {idea.get('reasoning_summary', '')}")
            st.caption(f"Crowding: {idea.get('crowding_reasoning', '')}")
            if idea.get("end_of_line_reason"):
                st.caption(f"End-of-line: {idea.get('end_of_line_reason', '')}")

            _render_sources(idea, theme_lookup)

            companies = idea.get("best_positioned_companies") or []
            if not companies:
                st.warning("No companies returned for this catalyst.")
                continue

            st.markdown("**Best positioned companies**")
            for cidx, company in enumerate(companies):
                symbol = str(company.get("symbol", "")).upper().strip()
                rationale = str(company.get("rationale", "")).strip()
                exposure = str(company.get("exposure", "")).strip()
                vs_peers = str(company.get("vs_peers", "")).strip()

                left, right_a, right_b = st.columns([5, 1.6, 1.9])
                left.markdown(f"**`{symbol}`** - {rationale or 'No rationale provided.'}")
                left.caption(f"Exposure: {exposure or 'Not specified'}")
                left.caption(f"Peer comparison: {vs_peers or 'Not specified'}")

                if right_a.button("Add", key=f"add_{idx}_{cidx}_{symbol}", use_container_width=True):
                    idea_id, err = _create_watchlist_idea(idea, company)
                    if err:
                        st.error(err)
                    else:
                        st.success(f"Added {symbol} to watchlist.")
                        st.session_state.selected_idea_id = idea_id

                if right_b.button("Deep Research", key=f"research_{idx}_{cidx}_{symbol}", use_container_width=True):
                    _run_deep_research_from_scan(idea, company, theme_lookup, title)


def render_watchlist() -> None:
    st.markdown("<div class='cr-section-title'>Watchlist</div>", unsafe_allow_html=True)

    with st.expander("Add Idea Manually", expanded=False):
        with st.form("manual_idea_form"):
            c1, c2 = st.columns(2)
            ticker = c1.text_input("Ticker")
            theme = c2.text_input("Catalyst Theme")
            hypothesis = st.text_area("Hypothesis", height=120)
            status = st.selectbox("Status", ["Monitoring", "Active", "Hit", "Invalidated"], index=0)
            submitted = st.form_submit_button("Create Idea")
            if submitted:
                r = api_post(
                    "/ideas/manual",
                    json_data={
                        "ticker": ticker,
                        "catalyst_theme": theme,
                        "hypothesis": hypothesis,
                        "status": status,
                    },
                )
                if r.status_code == 200:
                    st.success("Manual idea created.")
                    st.rerun()
                else:
                    st.error(f"Create failed: {r.text}")

    f1, f2, f3, f4 = st.columns([1.2, 1.4, 1.2, 1.2])
    with f1:
        status_filter = st.selectbox("Status", ["All", "Monitoring", "Active", "Hit", "Invalidated", "Archived"], index=0)
    with f2:
        theme_filter = st.text_input("Theme filter", "")
    with f3:
        sort_by = st.selectbox("Sort by", ["total", "created_at", "ticker"], index=0)
    with f4:
        search_query = st.text_input("Search", "").strip().lower()

    r1, r2 = st.columns(2)
    with r1:
        min_score = st.slider("Min total", 1, 10, 1)
    with r2:
        max_score = st.slider("Max total", 1, 10, 10)

    params: dict[str, Any] = {"sort_by": sort_by, "min_score": min_score, "max_score": max_score}
    if status_filter != "All":
        params["status"] = status_filter
    if theme_filter:
        params["theme"] = theme_filter

    r = api_get("/ideas", params=params)
    if r.status_code != 200:
        st.error(f"Failed to load ideas: {r.text}")
        return
    ideas = r.json()
    if search_query:
        ideas = [
            item
            for item in ideas
            if search_query in str(item.get("ticker", "")).lower()
            or search_query in str(item.get("catalyst_theme", "")).lower()
            or search_query in str(item.get("catalyst_summary", "")).lower()
        ]
    if not ideas:
        st.info("Watchlist is empty for current filters.")
        return

    st.caption(f"{len(ideas)} ideas")
    option_map = {
        f"{item.get('id')} | {item.get('ticker', '')} | {str(item.get('catalyst_summary', ''))[:70]}": int(item.get("id"))
        for item in ideas
    }
    selected_labels = st.multiselect("Bulk archive selection", list(option_map.keys()))
    if st.button("Bulk Archive Selected", use_container_width=False):
        selected_ids = [option_map[label] for label in selected_labels]
        r_bulk = api_post("/ideas/bulk-archive", json_data={"ids": selected_ids})
        if r_bulk.status_code == 200:
            if st.session_state.get("selected_idea_id") in selected_ids:
                st.session_state.selected_idea_id = None
            st.success("Bulk archive complete.")
            st.rerun()
        else:
            st.error(f"Bulk archive failed: {r_bulk.text}")

    for item in ideas:
        idea_id = int(item.get("id"))
        with st.container(border=True):
            left, middle, right = st.columns([3.2, 2.0, 2.1])
            left.markdown(f"### {item.get('ticker', '')} - {item.get('company', '')}")
            left.caption(f"Status: {item.get('status', '')} | Theme: {item.get('catalyst_theme', '')}")
            left.markdown(str(item.get("catalyst_summary", "")))

            middle.markdown(
                f"- Total: `{item.get('total', 'n/a')}`\n"
                f"- Strategy fit: `{item.get('strategy_fit_score', 'n/a')}`\n"
                f"- Source quality: `{item.get('source_quality_score', 'n/a')}`\n"
                f"- Priced-in: `{item.get('priced_in_score', 'n/a')}`"
            )
            middle.caption(f"Updated: {item.get('thesis_last_updated_at') or item.get('created_at', '')}")

            a1, a2, a3 = right.columns(3)
            if a1.button("Deep Research", key=f"watch_research_{idea_id}", use_container_width=True):
                st.session_state.selected_idea_id = idea_id
                _set_page("Deep Research")
                st.rerun()
            if a2.button("Archive", key=f"watch_archive_{idea_id}", use_container_width=True):
                r_archive = api_delete(f"/ideas/{idea_id}")
                if r_archive.status_code == 200:
                    if st.session_state.get("selected_idea_id") == idea_id:
                        st.session_state.selected_idea_id = None
                    st.success(f"Archived {item.get('ticker')}.")
                    st.rerun()
                else:
                    st.error(f"Archive failed: {r_archive.text}")
            if a3.button("Delete", key=f"watch_delete_{idea_id}", use_container_width=True):
                r_delete = api_delete(f"/ideas/{idea_id}/permanent")
                if r_delete.status_code == 200:
                    if st.session_state.get("selected_idea_id") == idea_id:
                        st.session_state.selected_idea_id = None
                    st.success(f"Deleted {item.get('ticker')}.")
                    st.rerun()
                else:
                    st.error(f"Delete failed: {r_delete.text}")


def render_idea_detail() -> None:
    st.markdown("<div class='cr-section-title'>Deep Research</div>", unsafe_allow_html=True)
    idea_id = st.session_state.get("selected_idea_id")
    if not idea_id:
        st.info("Open Deep Research from a watchlist row or scanner card.")
        return

    r = api_get(f"/ideas/{idea_id}")
    if r.status_code != 200:
        st.session_state.selected_idea_id = None
        st.info("Selected idea is no longer available.")
        return

    idea = r.json()
    c1, c2, c3, c4 = st.columns(4)
    c1.metric("Ticker", idea.get("ticker", ""))
    c2.metric("Total", idea.get("total", "n/a"))
    c3.metric("Strategy Fit", idea.get("strategy_fit_score", "n/a"))
    c4.metric("Source Quality", idea.get("source_quality_score", "n/a"))

    report = idea.get("report_md")
    if report:
        st.markdown(report)
    else:
        st.info("No saved research report yet. Run Deep Research from Scanner or Watchlist.")


def _run_deep_research_from_future_catalyst(
    prediction: dict[str, Any],
    stock: dict[str, Any],
) -> None:
    symbol = str(stock.get("symbol", "")).upper().strip()
    idea_id, err = _create_watchlist_idea_from_future_catalyst(prediction, stock)
    if err:
        st.error(err)
        return

    catalyst_title = str(prediction.get("catalyst_title", "")).strip()
    catalyst_description = str(prediction.get("catalyst_description", "")).strip()
    probability_reasoning = str(prediction.get("probability_reasoning", "")).strip()
    catalyst_context = f"{catalyst_title}. {catalyst_description} Probability reasoning: {probability_reasoning}"

    payload = {
        "ticker": symbol,
        "catalyst_context": catalyst_context,
        "idea_id": idea_id,
        "hypothesis": str(stock.get("rationale", "")).strip(),
        "sources": [],
        "theme_title": "",
        "theme_headlines": [],
    }
    r = api_post("/research", json_data=payload)
    if r.status_code == 200:
        st.session_state.selected_idea_id = idea_id
        _set_page("Deep Research")
        st.rerun()
        return
    st.error(f"Research failed: {r.text}")


def render_future_catalysts() -> None:
    st.markdown("<div class='cr-section-title'>Future Catalysts Probability</div>", unsafe_allow_html=True)
    st.caption(
        "Predictions not yet in the news — inferred from economics, geopolitics, data, and logic"
    )

    c1, c2 = st.columns([1, 4])
    if c1.button("Generate Predictions", type="primary", key="future_gen_btn", use_container_width=True):
        with st.spinner("Generating future catalyst predictions..."):
            r = api_post("/future-catalysts/generate")
            if r.status_code == 200:
                st.session_state.future_catalysts_payload = r.json()
                st.session_state.future_catalysts_stocks_cache = {}
            else:
                st.error(f"Generate failed: {r.text}")

    payload = st.session_state.get("future_catalysts_payload", {}) or {}
    predictions = payload.get("predictions", [])
    if not predictions:
        st.info(
            "No predictions yet. Click Generate Predictions to infer future catalysts from world context."
        )
        return

    if payload.get("world_context_summary"):
        with st.expander("World context used", expanded=False):
            st.caption(payload.get("world_context_summary", ""))

    stocks_cache = st.session_state.get("future_catalysts_stocks_cache", {}) or {}

    for idx, pred in enumerate(predictions):
        pred_dict = pred if isinstance(pred, dict) else pred.model_dump()
        with st.container(border=True):
            title = str(pred_dict.get("catalyst_title", "")).strip() or "Untitled prediction"
            st.markdown(f"### #{idx + 1} {title}")
            st.markdown(f"**Why it could happen:** {pred_dict.get('catalyst_description', '')}")

            prob_pct = int(pred_dict.get("probability_pct", 50) or 50)
            st.markdown(f"**Probability:** `{prob_pct}%`")
            st.markdown(f"**Why that probability:** {pred_dict.get('probability_reasoning', '')}")
            st.caption(f"Time horizon: {pred_dict.get('time_horizon', '6-12 months')}")

            with st.expander("Confirmation / invalidation signals", expanded=False):
                conf = pred_dict.get("confirmation_signals", []) or []
                inv = pred_dict.get("invalidation_signals", []) or []
                if conf:
                    st.markdown("**Confirmation:**")
                    for s in conf:
                        st.markdown(f"- {s}")
                if inv:
                    st.markdown("**Invalidation:**")
                    for s in inv:
                        st.markdown(f"- {s}")

            if st.button(
                "Research stocks that benefit",
                key=f"future_stocks_{idx}",
                use_container_width=True,
            ):
                with st.spinner("Finding stocks..."):
                    r = api_post(
                        "/future-catalysts/stocks-for-catalyst",
                        json_data={
                            "catalyst_title": pred_dict.get("catalyst_title", ""),
                            "catalyst_description": pred_dict.get("catalyst_description", ""),
                            "probability_reasoning": pred_dict.get("probability_reasoning", ""),
                        },
                    )
                    if r.status_code == 200:
                        data = r.json()
                        stocks = data.get("stocks", []) or []
                        stocks_cache[idx] = stocks
                        st.session_state.future_catalysts_stocks_cache = stocks_cache
                        st.rerun()
                    else:
                        st.error(f"Stocks lookup failed: {r.text}")

            stocks = stocks_cache.get(idx, [])
            if stocks:
                st.markdown("**Stocks that would benefit**")
                for sidx, stock in enumerate(stocks):
                    stock_dict = stock if isinstance(stock, dict) else stock.model_dump()
                    symbol = str(stock_dict.get("symbol", "")).upper().strip()
                    rationale = str(stock_dict.get("rationale", "")).strip()
                    exposure = str(stock_dict.get("exposure", "")).strip()

                    left, btn_add, btn_research = st.columns([5, 1, 1])
                    left.markdown(f"**`{symbol}`** - {rationale or 'No rationale.'}")
                    left.caption(f"Exposure: {exposure or 'Not specified'}")

                    if btn_add.button(
                        "Add to watchlist",
                        key=f"future_add_{idx}_{sidx}_{symbol}",
                        use_container_width=True,
                    ):
                        idea_id, err = _create_watchlist_idea_from_future_catalyst(pred_dict, stock_dict)
                        if err:
                            st.error(err)
                        else:
                            st.success(f"Added {symbol} to watchlist.")

                    if btn_research.button(
                        "Deep Research",
                        key=f"future_research_{idx}_{sidx}_{symbol}",
                        use_container_width=True,
                    ):
                        _run_deep_research_from_future_catalyst(pred_dict, stock_dict)


def main() -> None:
    st.set_page_config(page_title="Catalyst Research", page_icon="CR", layout="wide")
    _load_css()
    _init_session_state()

    st.markdown("<div class='cr-page-title'>Catalyst Research AI</div>", unsafe_allow_html=True)
    st.markdown(
        "<div class='cr-page-subtitle'>Theme-driven catalyst discovery and thesis research workspace</div>",
        unsafe_allow_html=True,
    )

    nav_options = ["Future Catalysts", "Watchlist", "Deep Research"]
    _sync_navigation(nav_options)

    st.sidebar.markdown("## Navigation")
    page = st.sidebar.radio("Go to", nav_options, key="nav_page")
    st.session_state.page = page

    if page == "Future Catalysts":
        render_future_catalysts()
    elif page == "Watchlist":
        render_watchlist()
    else:
        render_idea_detail()


if __name__ == "__main__":
    main()
