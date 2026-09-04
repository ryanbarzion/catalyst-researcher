"""Catalyst engine: world context -> predictions -> validation; prediction -> US-listed beneficiaries."""

from __future__ import annotations

import logging
import uuid
from datetime import date, datetime, timedelta, timezone

from api.core.jobs import Job
from api.prompts.catalysts import RETRY_SUFFIX, build_candidates_messages, build_predict_messages
from api.schemas.catalysts import (
    Beneficiaries,
    CandidateDraft,
    CandidatesDraft,
    Company,
    ContextSummary,
    EvidencePoint,
    HeadlineOverlap,
    Prediction,
    PredictionDraft,
    PredictionsDraft,
    Probability,
    Rejected,
    Signal,
    Signals,
    SourceRef,
)
from api.schemas.news import WorldContext
from api.services import calendar, market, news, tickers
from api.services.llm import active_model, chat_json
from api.services.quality import lint_claim, lint_signal, lint_text, parse_iso_date

logger = logging.getLogger(__name__)

PREDICTION_COUNT = 4
ASK_COUNT = 4
RETRY_BELOW = 2
MIN_DEADLINE_DAYS = 14
MAX_DEADLINE_DAYS = 365
MAX_ADJUSTMENT_POINTS = 25
MAX_ADJUSTMENTS = 4
OVERLAP_ALREADY_IN_HEADLINES = 0.35
EVIDENCE_MIN_SHARED_TOKENS = 2
EVIDENCE_MIN_JACCARD = 0.15


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _clamp(value: int, lo: int, hi: int) -> int:
    return max(lo, min(hi, int(value)))


# ---------------------------------------------------------------- predictions


async def generate_predictions(job: Job, focus: str | None) -> tuple[list[Prediction], ContextSummary, str, list[str]]:
    """Run the full prediction pipeline, reporting progress on `job`."""
    job.progress("context", "Fetching world context")
    ctx = await news.get_world_context(hours=72, max_age_s=600)
    context_text, included = news.format_world_context_for_prompt(ctx, max_themes=12, per_theme=8, max_extra=90)
    job.note(f"{ctx.headline_count} headlines from {ctx.source_count} sources, {len(ctx.themes)} themes, {ctx.feeds_ok}/{ctx.feeds_total} feeds")
    summary = ContextSummary(
        fetched_at=ctx.fetched_at,
        window_hours=ctx.window_hours,
        headline_count=ctx.headline_count,
        source_count=ctx.source_count,
        feeds_ok=ctx.feeds_ok,
        feeds_total=ctx.feeds_total,
        theme_count=len(ctx.themes),
        headlines_in_prompt=included,
        failed_feeds=[f.name for f in ctx.feeds if not f.ok],
    )
    if ctx.headline_count == 0:
        raise RuntimeError("No headlines could be fetched, so there is no world context to reason from. Check the feed diagnostics at /catalysts/world-context.")

    job.progress("predict", "Asking the model for predictions", "one call; usually 1-3 minutes")
    today = date.today()
    system, user = build_predict_messages(context_text, calendar.format_for_prompt(today), focus, ASK_COUNT, today)
    draft = await chat_json(system, user, PredictionsDraft, "predictions")

    job.progress("validate", "Checking claims, arithmetic, citations, and dates")
    predictions, dropped, violations = validate_predictions(draft, ctx, today)
    if violations:
        logger.info("prediction validation: %d kept, %d dropped: %s", len(predictions), len(dropped), " || ".join(violations)[:2000])
    if len(predictions) < RETRY_BELOW and violations:
        job.note(f"{len(predictions)} passed; asking the model to fix {len(violations)} problems (another 1-3 minutes)")
        retry_user = user + RETRY_SUFFIX.format(violations="\n".join(f"- {v}" for v in violations[:12]))
        draft2 = await chat_json(system, retry_user, PredictionsDraft, "predictions")
        predictions2, dropped2, _ = validate_predictions(draft2, ctx, today)
        if len(predictions2) > len(predictions):
            predictions, dropped = predictions2, dropped2
            draft = draft2
    if not predictions:
        # keep the model's drafts rather than returning nothing; notes explain what failed
        predictions = [p for p in _lenient(draft, ctx, today)]
        dropped = []
    predictions = predictions[:PREDICTION_COUNT] if len(predictions) > PREDICTION_COUNT else predictions
    job.note(f"{len(predictions)} predictions kept" + (f", {len(dropped)} dropped" if dropped else ""))
    return predictions, summary, draft.focus_note.strip(), dropped


def validate_predictions(draft: PredictionsDraft, ctx: WorldContext, today: date) -> tuple[list[Prediction], list[str], list[str]]:
    """Return (kept predictions, dropped descriptions, violations to feed back to the model)."""
    kept: list[Prediction] = []
    dropped: list[str] = []
    violations: list[str] = []
    seen_claims: set[str] = set()
    for idx, item in enumerate(draft.predictions, start=1):
        problems, prediction = _validate_one(item, ctx, today)
        fatal = [p for p in problems if p.startswith("!")]
        if prediction is not None and not fatal:
            key = " ".join(sorted(news.headline_tokens(item.claim)))
            if key in seen_claims:
                dropped.append(f"{item.title}: duplicate of another prediction")
                continue
            seen_claims.add(key)
            kept.append(prediction)
        else:
            reason = "; ".join(p.lstrip("!") for p in fatal) or "invalid"
            dropped.append(f"{item.title}: {reason}")
            violations.append(f"Prediction {idx} ('{item.title}'): {reason}")
    return kept, dropped, violations


def _lenient(draft: PredictionsDraft, ctx: WorldContext, today: date) -> list[Prediction]:
    out: list[Prediction] = []
    for item in draft.predictions[:PREDICTION_COUNT]:
        problems, prediction = _validate_one(item, ctx, today, strict=False)
        if prediction is not None:
            prediction.validation_notes.extend(p.lstrip("!") for p in problems if p.startswith("!"))
            out.append(prediction)
    return out


def _validate_one(item: PredictionDraft, ctx: WorldContext, today: date, strict: bool = True) -> tuple[list[str], Prediction | None]:
    """Fatal problems are prefixed with '!'; the rest become validation_notes."""
    problems: list[str] = []
    headlines = {h.id: h for h in ctx.headlines}

    # claim
    for v in lint_claim(item.claim):
        problems.append("!" + v)
    for v in lint_text(item.thesis):
        problems.append("thesis " + v)

    # deadline
    deadline = parse_iso_date(item.resolution_deadline)
    if deadline is None:
        problems.append("!resolution_deadline is not a YYYY-MM-DD date")
        deadline = today + timedelta(days=90)
    else:
        min_d, max_d = today + timedelta(days=MIN_DEADLINE_DAYS), today + timedelta(days=MAX_DEADLINE_DAYS)
        if deadline < min_d:
            problems.append(f"!resolution_deadline {deadline} is sooner than {min_d}")
        elif deadline > max_d:
            problems.append(f"!resolution_deadline {deadline} is later than {max_d}")
    if item.resolution.type == "other" and strict:
        problems.append("resolution type is 'other'; a scheduled event, announcement, data print, filing, or level would be checkable")
    if len(item.resolution.threshold.strip()) < 8:
        problems.append("!resolution threshold is missing; say exactly what counts as YES")

    # probability ledger
    prob, prob_notes = _validate_probability(item)
    problems.extend(prob_notes)

    # evidence relevance
    supporting = _filter_evidence(item.evidence.supporting, headlines)
    contrary = _filter_evidence(item.evidence.contrary, headlines, allow_uncited=True)
    if len(supporting) < 2:
        problems.append("!fewer than 2 supporting evidence points cite headlines that actually contain the point")
    if not contrary:
        problems.append("!no contrary evidence point given")

    # signals
    signals, signal_notes = _validate_signals(item, prob.estimate_pct, today, deadline)
    problems.extend(signal_notes)
    if strict and (len(signals.confirmation) < 2 or len(signals.invalidation) < 2):
        problems.append("!fewer than 2 valid confirmation or invalidation signals (each needs an observable event, a named source, a date on or before the deadline, and a probability that moves in the right direction)")

    # sources and overlap
    cited = [hid for point in supporting + contrary for hid in point.headline_ids]
    sources = _sources(cited, headlines)
    overlap = _best_overlap(item.claim, ctx)

    prediction = Prediction(
        id=uuid.uuid4().hex[:8],
        title=item.title.strip()[:160],
        claim=item.claim.strip(),
        resolution=item.resolution,
        resolution_deadline=deadline.isoformat(),
        thesis=item.thesis.strip(),
        probability=prob,
        evidence=item.evidence.model_copy(update={"supporting": supporting, "contrary": contrary}),
        already_in_headlines=item.already_in_headlines,
        headline_overlap=overlap,
        signals=signals,
        search_terms=[t.strip() for t in item.search_terms if t.strip()][:4],
        sources=sources,
        validation_notes=[p for p in problems if not p.startswith("!")],
    )
    return problems, prediction


def _validate_probability(item: PredictionDraft) -> tuple[Probability, list[str]]:
    notes: list[str] = []
    p = item.probability
    base = _clamp(p.base_rate_pct, 1, 99)
    adjustments = []
    for adj in p.adjustments[:MAX_ADJUSTMENTS]:
        points = _clamp(adj.points, -MAX_ADJUSTMENT_POINTS, MAX_ADJUSTMENT_POINTS)
        if points != adj.points:
            notes.append(f"adjustment '{adj.factor}' capped at {points:+d} points")
        adjustments.append(adj.model_copy(update={"points": points}))
    if len(p.adjustments) > MAX_ADJUSTMENTS:
        notes.append(f"only the first {MAX_ADJUSTMENTS} adjustments were kept")
    ledger = _clamp(base + sum(a.points for a in adjustments), 1, 99)
    estimate = _clamp(p.estimate_pct, 1, 99)
    if abs(ledger - estimate) > 3:
        notes.append(f"estimate {estimate}% did not match the ledger ({base}% base {sum(a.points for a in adjustments):+d}); recomputed to {ledger}%")
        estimate = ledger
    low, high = _clamp(p.range_low_pct, 1, 99), _clamp(p.range_high_pct, 1, 99)
    if low > high:
        low, high = high, low
    if not (low <= estimate <= high):
        low, high = min(low, estimate), max(high, estimate)
        notes.append("range widened to contain the estimate")
    width = high - low
    confidence = "high" if width <= 15 else "medium" if width <= 30 else "low"
    if not p.reference_class.strip():
        notes.append("no reference class named for the base rate")
    prob = Probability(
        reference_class=p.reference_class.strip(),
        base_rate_pct=base,
        adjustments=adjustments,
        estimate_pct=estimate,
        range_low_pct=low,
        range_high_pct=high,
        confidence=confidence,
    )
    return prob, notes


def _filter_evidence(points: list[EvidencePoint], headlines: dict, allow_uncited: bool = False) -> list[EvidencePoint]:
    out: list[EvidencePoint] = []
    for point in points:
        text = point.point.strip()
        if not text or lint_text(text):
            continue
        point_tokens = news.headline_tokens(text)
        valid: list[str] = []
        for hid in point.headline_ids:
            h = headlines.get(hid.strip().upper())
            if h is None:
                continue
            h_tokens = news.headline_tokens(h.title)
            shared = len(point_tokens & h_tokens)
            if shared >= EVIDENCE_MIN_SHARED_TOKENS or news.jaccard(point_tokens, h_tokens) >= EVIDENCE_MIN_JACCARD:
                valid.append(h.id)
        if valid or allow_uncited:
            out.append(EvidencePoint(point=text, headline_ids=valid))
    return out


def _validate_signals(item: PredictionDraft, estimate: int, today: date, deadline: date) -> tuple[Signals, list[str]]:
    notes: list[str] = []

    def clean(raw: list, direction: str) -> list[Signal]:
        out: list[Signal] = []
        for s in raw:
            problems = lint_signal(s.signal, s.where_to_check)
            if problems:
                notes.append(f"{direction} signal dropped: {problems[0]}")
                continue
            by_when = parse_iso_date(s.by_when)
            if by_when is None or by_when < today or by_when > deadline:
                by_when = deadline
                notes.append(f"{direction} signal date moved to the deadline")
            prob = _clamp(s.prob_if_observed_pct, 1, 99)
            if direction == "confirmation" and prob < estimate + 5:
                notes.append(f"confirmation signal dropped: it would not raise the estimate ({prob}% vs {estimate}%)")
                continue
            if direction == "invalidation" and prob > estimate - 5:
                notes.append(f"invalidation signal dropped: it would not lower the estimate ({prob}% vs {estimate}%)")
                continue
            out.append(Signal(signal=s.signal.strip(), where_to_check=s.where_to_check.strip(), by_when=by_when.isoformat(), prob_if_observed_pct=prob))
            if len(out) >= 4:
                break
        return out

    return Signals(confirmation=clean(item.signals.confirmation, "confirmation"), invalidation=clean(item.signals.invalidation, "invalidation")), notes


def _sources(ids: list[str], headlines: dict) -> list[SourceRef]:
    seen: set[str] = set()
    out: list[SourceRef] = []
    for hid in ids:
        h = headlines.get(hid)
        if h is None or h.id in seen:
            continue
        seen.add(h.id)
        out.append(SourceRef(id=h.id, title=h.title, source=h.source, url=h.url, published=h.published))
    return out


def _best_overlap(claim: str, ctx: WorldContext) -> HeadlineOverlap | None:
    claim_tokens = news.headline_tokens(claim)
    best: HeadlineOverlap | None = None
    for h in ctx.headlines:
        score = news.jaccard(claim_tokens, news.headline_tokens(h.title))
        if best is None or score > best.score:
            best = HeadlineOverlap(headline_id=h.id, title=h.title, score=round(score, 3))
    return best


# ---------------------------------------------------------------- beneficiaries


async def find_beneficiaries(job: Job, prediction: Prediction) -> Beneficiaries:
    job.progress("candidates", "Asking the model for exposed companies", "one call; usually 30-90s")
    system, user = build_candidates_messages(
        claim=prediction.claim,
        thesis=prediction.thesis,
        resolution_type=prediction.resolution.type,
        resolution_source=prediction.resolution.source,
        threshold=prediction.resolution.threshold,
        deadline=prediction.resolution_deadline,
        estimate_pct=prediction.probability.estimate_pct,
    )
    draft = await chat_json(system, user, CandidatesDraft, "candidates")

    job.progress("validate_tickers", "Checking tickers against NYSE and Nasdaq listings")
    companies, rejected = validate_candidates(draft.candidates)
    job.note(f"{len(companies)} US-listed, {len(rejected)} dropped")

    job.progress("quotes", "Fetching delayed quotes")
    quotes = await market.aget_quotes([c.ticker for c in companies]) if companies else {}
    for company in companies:
        company.quote = quotes.get(company.ticker)
    priced = sum(1 for c in companies if c.quote is not None)
    job.note(f"{priced}/{len(companies)} quotes available")

    note = None
    if len(companies) < 4:
        note = f"Only {len(companies)} US-listed matches found for this catalyst."
    with_cap = [c for c in companies if c.quote and c.quote.market_cap]
    small_caps = sum(1 for c in with_cap if c.quote.market_cap < 50e9)
    if len(with_cap) >= 3 and small_caps == 0:
        note = (note + " " if note else "") + "All matches are large caps; the model did not find smaller pure plays."
    companies.sort(key=lambda c: (c.direction != "benefits", c.linkage != "direct", c.exposure_type != "pure_play"))
    return Beneficiaries(companies=companies, rejected=rejected, as_of=_now_iso(), model=active_model(), note=note)


def validate_candidates(candidates: list[CandidateDraft]) -> tuple[list[Company], list[Rejected]]:
    """SEC-verify each candidate: right exchange, right company for the ticker, operating company."""
    companies: list[Company] = []
    rejected: list[Rejected] = []
    seen: set[str] = set()
    for cand in candidates:
        symbol = tickers.normalize_symbol(cand.ticker)
        name = cand.company_name.strip()
        match = tickers.lookup(symbol) if symbol else None
        replaced_from: str | None = None

        if match is None or match.exchange not in tickers.US_EXCHANGES or not tickers.name_matches(match, name):
            alt = _search_by_name(name)
            if alt is not None:
                if match is None or alt.ticker != symbol:
                    replaced_from = symbol or None
                match = alt
                symbol = alt.ticker
            else:
                reason = "not found on NYSE or Nasdaq" if match is None or match.exchange not in tickers.US_EXCHANGES else f"ticker belongs to {match.name}, not {name}"
                rejected.append(Rejected(ticker=cand.ticker.upper(), company_name=name, reason=reason))
                continue

        if not tickers.is_operating_company(match):
            rejected.append(Rejected(ticker=symbol, company_name=name, reason="fund or trust, not an operating company"))
            continue
        if symbol in seen:
            continue
        seen.add(symbol)
        companies.append(
            Company(
                ticker=symbol,
                company_name=_title_case(match.name),
                exchange=match.exchange,
                direction=cand.direction,
                exposure_type=cand.exposure_type,
                segment=cand.segment.strip(),
                mechanism=cand.mechanism.strip(),
                time_to_impact=cand.time_to_impact,
                linkage=cand.linkage,
                replaced_from=replaced_from,
            )
        )
    return companies, rejected


_NAME_SUFFIXES = {"inc", "inc.", "corp", "corp.", "corporation", "co", "co.", "company", "plc", "ltd", "ltd.", "limited", "holdings", "holding", "group", "the", "llc", "sa", "nv", "ag", "se", "lp", "incorporated"}


def _search_by_name(name: str):
    """Find a US-listed match for a company name, trying progressively shorter forms."""
    if not name.strip():
        return None
    words = [w for w in name.replace(",", " ").split() if w]
    core = [w for w in words if w.lower() not in _NAME_SUFFIXES]
    queries = [name.strip()]
    if core and core != words:
        queries.append(" ".join(core))
    if len(core) > 2:
        queries.append(" ".join(core[:2]))
    seen: set[str] = set()
    for query in queries:
        if query.lower() in seen:
            continue
        seen.add(query.lower())
        for m in tickers.search(query, limit=8):
            if m.exchange in tickers.US_EXCHANGES and tickers.name_matches(m, name) and tickers.is_operating_company(m):
                return m
    return None


def _title_case(name: str) -> str:
    if not name:
        return name
    if name.upper() != name:
        return name
    small = {"of", "and", "the", "for", "de", "&"}
    words = []
    for i, word in enumerate(name.lower().split()):
        if word in {"inc", "inc.", "corp", "corp.", "plc", "ltd", "llc", "co", "co.", "sa", "nv", "ag", "se", "lp"}:
            words.append(word.upper() if word.rstrip(".") in {"plc", "llc", "sa", "nv", "ag", "se", "lp"} else word.capitalize())
        elif word in small and i > 0:
            words.append(word)
        else:
            words.append(word.capitalize())
    return " ".join(words)
