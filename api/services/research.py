"""Research engine: watchlist item -> market snapshot + evidence -> structured report."""

from __future__ import annotations

import asyncio
import logging
from collections import defaultdict
from datetime import date, datetime, timedelta, timezone
from typing import Any

from api.core.jobs import Job
from api.prompts.research import build_research_messages
from api.schemas.catalysts import Signal, Signals
from api.schemas.news import Headline
from api.schemas.research import (
    EvidenceItem,
    MarketSnapshot,
    NewsVolume,
    NewsWeek,
    ResearchDraft,
    ResearchReport,
)
from api.services import guardrails, market, news
from api.services.llm import active_model, chat_json
from api.services.quality import lint_signal, mentions_numbers_from, parse_iso_date

logger = logging.getLogger(__name__)


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _pct(value: float | None) -> str:
    return "n/a" if value is None else f"{value:+.1f}%"


def _num(value: float | None, unit: str = "") -> str:
    return "n/a" if value is None else f"{value:,.2f}{unit}"


async def run_research(job: Job, item_id: int, ticker: str, company_name: str, snapshot: dict[str, Any]) -> ResearchReport:
    prediction: dict[str, Any] = snapshot.get("prediction") or {}
    company: dict[str, Any] = snapshot.get("company") or {}
    catalyst_title = prediction.get("title") or "catalyst"
    claim = prediction.get("claim") or catalyst_title
    thesis = prediction.get("thesis") or ""
    estimate = int((prediction.get("probability") or {}).get("estimate_pct") or 50)
    deadline = prediction.get("resolution_deadline") or (date.today() + timedelta(days=180)).isoformat()
    search_terms = [t for t in (prediction.get("search_terms") or []) if t][:4]
    first_seen = _first_seen(prediction.get("sources") or [])

    job.progress("market", "Fetching quote, profile, and six-month history")
    quote_task = market.aget_quotes([ticker])
    profile_task = market.aget_profile(ticker)
    history_task = market.aget_history_batch([ticker, "SPY"], "6mo")
    quotes, profile, histories = await asyncio.gather(quote_task, profile_task, history_task, return_exceptions=True)
    quote = quotes.get(ticker) if isinstance(quotes, dict) else None
    profile = profile if not isinstance(profile, BaseException) else None
    histories = histories if isinstance(histories, dict) else {}
    market_snapshot = _build_snapshot(ticker, company_name, quote, profile, histories.get(ticker), histories.get("SPY"), first_seen)
    job.note("quote available" if market_snapshot.quote_available else "no quote (provider unavailable); using history only")

    job.progress("evidence", "Searching recent news for the company and the catalyst")
    terms = " ".join(search_terms[:2]) if search_terms else catalyst_title
    short_name = _short_name(company_name or ticker)
    queries = [
        (f'"{short_name}" {terms}', 30, 12, "company+catalyst"),
        (f'"{short_name}" stock', 21, 15, "company"),
        (f"{terms}", 14, 10, "catalyst"),
    ]
    results = await asyncio.gather(*[news.google_news(q, days=d, limit=n) for q, d, n, _ in queries], return_exceptions=True)
    evidence = _merge_evidence(results, [q[3] for q in queries])
    company_items = [e for e in evidence if e.query in ("company", "company+catalyst")]
    news_volume = _news_volume(company_items, search_terms or [catalyst_title])
    job.note(f"{len(evidence)} items; {news_volume.total} about the company in the last 3 weeks")

    prior, prior_reason = priced_in_prior(market_snapshot, news_volume)

    job.progress("analyze", "Writing the note", "one call; usually 1-3 minutes")
    system, user = build_research_messages(
        company_name=company_name or ticker,
        ticker=ticker,
        sector_line=_sector_line(market_snapshot),
        claim=claim,
        thesis=thesis,
        resolution=_resolution_text(prediction.get("resolution") or {}),
        deadline=deadline,
        estimate_pct=estimate,
        segment=company.get("segment") or "",
        mechanism=company.get("mechanism") or "",
        exposure_type=company.get("exposure_type") or "",
        linkage=company.get("linkage") or "",
        time_to_impact=company.get("time_to_impact") or "",
        as_of=market_snapshot.as_of or "unknown",
        snapshot_text=_snapshot_text(market_snapshot),
        prior=prior,
        prior_reason=prior_reason,
        news_volume_text=_news_volume_text(news_volume),
        evidence_text=_evidence_text(evidence),
    )
    draft = await chat_json(system, user, ResearchDraft, "research")

    job.progress("check", "Checking citations, dates, and wording")
    report, notes = finalize_report(draft, item_id, ticker, company_name, catalyst_title, estimate, deadline, market_snapshot, news_volume, evidence, prior)
    job.note(f"{len(notes)} adjustments" if notes else "clean")
    return report


# ---------------------------------------------------------------- pieces


def _first_seen(sources: list[dict[str, Any]]) -> str | None:
    dates = [parse_iso_date(s.get("published")) for s in sources if s.get("published")]
    dates = [d for d in dates if d]
    return min(dates).isoformat() if dates else None


def _short_name(name: str) -> str:
    words = name.replace(",", "").split()
    drop = {"inc", "inc.", "corp", "corp.", "corporation", "co", "co.", "company", "plc", "ltd", "ltd.", "holdings", "holding", "group", "the", "llc", "sa", "nv", "ag", "se", "lp", "incorporated"}
    kept = [w for w in words if w.lower() not in drop]
    return " ".join(kept[:3]) if kept else name


def _build_snapshot(ticker: str, name: str, quote, profile, history, spy, first_seen: str | None) -> MarketSnapshot:
    snap = MarketSnapshot(symbol=ticker, name=name or (profile.name if profile and profile.name else ticker))
    if profile:
        snap.sector, snap.industry = profile.sector, profile.industry
        snap.market_cap = profile.market_cap
    if quote:
        snap.quote_available = True
        snap.price, snap.change_pct, snap.currency = quote.price, quote.change_pct, quote.currency
        snap.market_cap = quote.market_cap or snap.market_cap
        snap.pct_of_52w_range = quote.pct_of_52w_range
        snap.as_of = quote.as_of
    if history:
        snap.ret_1w, snap.ret_1m, snap.ret_3m, snap.ret_6m = history.ret_1w, history.ret_1m, history.ret_3m, history.ret_6m
        snap.volume_ratio_10d_vs_6m = getattr(history, "volume_ratio_10d_vs_6m", None)
        snap.as_of = snap.as_of or history.as_of
        if first_seen:
            snap.first_seen_date = first_seen
            snap.ret_since_first_seen = history.return_since(first_seen)
    if spy:
        snap.spy_ret_1m, snap.spy_ret_3m = spy.ret_1m, spy.ret_3m
        if snap.ret_1m is not None and spy.ret_1m is not None:
            snap.rel_1m_vs_spy = round(snap.ret_1m - spy.ret_1m, 2)
        if snap.ret_3m is not None and spy.ret_3m is not None:
            snap.rel_3m_vs_spy = round(snap.ret_3m - spy.ret_3m, 2)
        if first_seen and snap.ret_since_first_seen is not None:
            spy_since = spy.return_since(first_seen)
            if spy_since is not None:
                snap.rel_since_first_seen_vs_spy = round(snap.ret_since_first_seen - spy_since, 2)
    return snap


def _merge_evidence(results: list, labels: list[str]) -> list[EvidenceItem]:
    out: list[EvidenceItem] = []
    seen_titles: set[str] = set()
    seen_urls: set[str] = set()
    n = 0
    for result, label in zip(results, labels):
        if isinstance(result, BaseException) or not result:
            continue
        for h in result:
            if not isinstance(h, Headline):
                continue
            key = news.normalize_title(h.title)
            if key in seen_titles or (h.url and h.url in seen_urls):
                continue
            seen_titles.add(key)
            if h.url:
                seen_urls.add(h.url)
            n += 1
            out.append(EvidenceItem(id=f"E{n}", title=h.title, source=h.source, published=h.published, url=h.url, query=label))
    out.sort(key=lambda e: (e.published or ""), reverse=True)
    for i, e in enumerate(out, start=1):
        e.id = f"E{i}"
    return out


def _news_volume(items: list[EvidenceItem], terms: list[str]) -> NewsVolume:
    term_tokens = set()
    for t in terms:
        term_tokens |= news.headline_tokens(t)
    weeks: dict[str, list[int]] = defaultdict(lambda: [0, 0])
    total = 0
    mentions = 0
    for e in items:
        d = parse_iso_date(e.published)
        if d is None:
            continue
        week_start = (d - timedelta(days=d.weekday())).isoformat()
        weeks[week_start][0] += 1
        total += 1
        if term_tokens and len(news.headline_tokens(e.title) & term_tokens) >= 1:
            weeks[week_start][1] += 1
            mentions += 1
    rows = [NewsWeek(week_start=k, count=v[0], catalyst_mentions=v[1]) for k, v in sorted(weeks.items())]
    return NewsVolume(weeks=rows, total=total, catalyst_mentions=mentions, share_mentioning_catalyst=round(mentions / total, 2) if total else 0.0)


def priced_in_prior(snap: MarketSnapshot, vol: NewsVolume) -> tuple[str, str]:
    """Rule-based prior from relative return, volume, and news share."""
    rel = snap.rel_since_first_seen_vs_spy if snap.rel_since_first_seen_vs_spy is not None else snap.rel_1m_vs_spy
    share = vol.share_mentioning_catalyst
    window = "since first headline" if snap.rel_since_first_seen_vs_spy is not None else "over 1 month"
    if rel is None:
        return "partial", "no return data available; defaulting to partial"
    if rel >= 15 and share >= 0.4:
        return "high", f"stock is {rel:+.1f}% vs SPY {window} and {share:.0%} of recent company headlines mention the catalyst"
    if abs(rel) < 5 and share < 0.15:
        return "low", f"stock is {rel:+.1f}% vs SPY {window} and only {share:.0%} of recent company headlines mention the catalyst"
    if rel >= 10 or share >= 0.3:
        return "partial", f"stock is {rel:+.1f}% vs SPY {window}; {share:.0%} of recent company headlines mention the catalyst"
    return "low", f"stock is {rel:+.1f}% vs SPY {window}; {share:.0%} of recent company headlines mention the catalyst"


def _sector_line(snap: MarketSnapshot) -> str:
    parts = [p for p in [snap.sector, snap.industry] if p]
    cap = f"market cap {snap.market_cap / 1e9:,.1f}B" if snap.market_cap else "market cap n/a"
    return (", ".join(parts) + ", " if parts else "") + cap


def _resolution_text(res: dict[str, Any]) -> str:
    if not res:
        return "not specified"
    return f"{res.get('type', 'other')} via {res.get('source', 'unspecified source')}; YES when {res.get('threshold', 'unspecified')}"


def _snapshot_text(s: MarketSnapshot) -> str:
    lines = [
        f"- price {_num(s.price)} {s.currency or ''} (day {_pct(s.change_pct)}); position in 52-week range {_num(s.pct_of_52w_range, '%')}",
        f"- returns: 1w {_pct(s.ret_1w)}, 1m {_pct(s.ret_1m)}, 3m {_pct(s.ret_3m)}, 6m {_pct(s.ret_6m)}",
        f"- rel vs SPY: 1m {_pct(s.rel_1m_vs_spy)}, 3m {_pct(s.rel_3m_vs_spy)}",
        f"- since first catalyst headline ({s.first_seen_date or 'unknown date'}): stock {_pct(s.ret_since_first_seen)}, rel vs SPY {_pct(s.rel_since_first_seen_vs_spy)}",
        f"- volume ratio (last 10 sessions vs 6-month mean): {_num(s.volume_ratio_10d_vs_6m)}",
    ]
    if not s.quote_available:
        lines.append("- live quote unavailable; price fields come from the last close in the history")
    return "\n".join(lines)


def _news_volume_text(v: NewsVolume) -> str:
    if not v.weeks:
        return "- no dated company headlines found in the last 3 weeks"
    rows = [f"- week of {w.week_start}: {w.count} headlines, {w.catalyst_mentions} mentioning the catalyst" for w in v.weeks]
    rows.append(f"- total {v.total}; share mentioning the catalyst {v.share_mentioning_catalyst:.2f}")
    return "\n".join(rows)


def _evidence_text(items: list[EvidenceItem]) -> str:
    if not items:
        return "- no recent news found; reason from the snapshot and general knowledge, and say so"
    return "\n".join(f"[{e.id}] ({e.source or 'unknown'}, {e.published[:10] if e.published else 'undated'}; {e.query}) {e.title}" for e in items)


def finalize_report(
    draft: ResearchDraft,
    item_id: int,
    ticker: str,
    company_name: str,
    catalyst_title: str,
    estimate: int,
    deadline: str,
    snap: MarketSnapshot,
    vol: NewsVolume,
    evidence: list[EvidenceItem],
    prior: str,
) -> tuple[ResearchReport, list[str]]:
    notes: list[str] = []
    valid_ids = {e.id for e in evidence}
    today = date.today()
    deadline_d = parse_iso_date(deadline) or (today + timedelta(days=180))

    steps = []
    for step in draft.what_must_happen:
        ids = [i for i in step.evidence_ids if i in valid_ids]
        status = step.status
        if status == "done" and not ids:
            status = "unknown"
            notes.append(f"step '{step.step[:40]}' marked done without evidence; set to unknown")
        steps.append(step.model_copy(update={"status": status, "evidence_ids": ids}))

    carried = estimate
    revised = max(1, min(99, draft.catalyst_probability.revised_pct))
    reason = draft.catalyst_probability.revision_reason.strip()
    if abs(revised - carried) > 5 and not reason:
        notes.append("probability revision had no reason; carried estimate kept")
        revised = carried
    capture = max(1, min(99, draft.company_capture.probability_pct))
    joint = max(1, min(99, round(revised * capture / 100)))

    priced = draft.priced_in
    snapshot_numbers = [v for v in [snap.rel_1m_vs_spy, snap.rel_3m_vs_spy, snap.rel_since_first_seen_vs_spy, snap.ret_1m, snap.ret_3m, snap.ret_6m, snap.volume_ratio_10d_vs_6m, snap.pct_of_52w_range, vol.share_mentioning_catalyst * 100, vol.share_mentioning_catalyst] if v is not None]
    if mentions_numbers_from(priced.rationale, snapshot_numbers) < 2:
        notes.append("priced-in rationale did not quote two snapshot numbers")
    verdict = priced.verdict
    if verdict != prior and not priced.disagrees_with_prior_because.strip():
        notes.append(f"priced-in verdict '{verdict}' disagreed with the data prior '{prior}' without a reason; prior used")
        verdict = prior
    priced = priced.model_copy(update={"verdict": verdict, "evidence_ids": [i for i in priced.evidence_ids if i in valid_ids], "rationale": guardrails.scrub(priced.rationale)})

    def clean_signals(raw, direction: str) -> list[Signal]:
        out: list[Signal] = []
        for s in raw:
            if lint_signal(s.signal, s.where_to_check):
                notes.append(f"{direction} signal dropped: not observable or no source")
                continue
            by_when = parse_iso_date(s.by_when)
            if by_when is None or by_when < today or by_when > deadline_d:
                by_when = deadline_d
            prob = max(1, min(99, s.prob_if_observed_pct))
            if direction == "confirmation" and prob < revised + 5:
                continue
            if direction == "invalidation" and prob > revised - 5:
                continue
            out.append(Signal(signal=s.signal.strip(), where_to_check=s.where_to_check.strip(), by_when=by_when.isoformat(), prob_if_observed_pct=prob))
            if len(out) >= 4:
                break
        return out

    signals = Signals(confirmation=clean_signals(draft.signals.confirmation, "confirmation"), invalidation=clean_signals(draft.signals.invalidation, "invalidation"))

    key_dates = []
    for kd in draft.key_dates:
        d = parse_iso_date(kd.date)
        if d is None:
            continue
        key_dates.append(kd.model_copy(update={"date": d.isoformat()}))
    key_dates.sort(key=lambda k: k.date)

    scrubbed = 0
    summary = guardrails.scrub(draft.summary)
    scrubbed += summary != draft.summary
    link = draft.catalyst_link.model_copy(update={"rationale": guardrails.scrub(draft.catalyst_link.rationale), "mechanism": guardrails.scrub(draft.catalyst_link.mechanism)})
    risks = [r.model_copy(update={"risk": guardrails.scrub(r.risk), "mitigant": guardrails.scrub(r.mitigant)}) for r in draft.risks[:5]]
    if scrubbed:
        notes.append("trade-instruction wording was neutralized")

    report = ResearchReport(
        watchlist_id=item_id,
        ticker=ticker,
        company_name=company_name,
        catalyst_title=catalyst_title,
        generated_at=_now_iso(),
        model=active_model(),
        summary=summary,
        catalyst_link=link,
        what_must_happen=steps,
        catalyst_probability=draft.catalyst_probability.model_copy(update={"carried_pct": carried, "revised_pct": revised, "revision_reason": reason if revised != carried else ""}),
        company_capture=draft.company_capture.model_copy(update={"probability_pct": capture}),
        joint_probability_pct=joint,
        priced_in=priced,
        priced_in_prior=prior,
        key_dates=key_dates[:6],
        signals=signals,
        risks=risks,
        snapshot=snap,
        news_volume=vol,
        sources=evidence,
        notes=notes,
    )
    return report, notes
