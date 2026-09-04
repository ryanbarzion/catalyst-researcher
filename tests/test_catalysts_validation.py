"""Tests for api.services.catalysts: prediction validation, candidate ticker validation, beneficiaries.

Everything is offline: the world context is synthetic, the LLM is the LLM_MOCK fixture (or a patched
``chat_json``), and the SEC directory / Yahoo quotes are replaced at the service boundary.
"""

from __future__ import annotations

from datetime import date, datetime, timedelta, timezone

import pytest

from api.core.jobs import Job
from api.schemas.catalysts import CandidateDraft, CandidatesDraft, Prediction, PredictionDraft, PredictionsDraft, SignalDraft
from api.schemas.market import Quote, TickerMatch
from api.schemas.news import FeedResult, Headline, SourceCount, Theme, WorldContext
from api.services import catalysts, market, news, tickers
from api.services.catalysts import find_beneficiaries, validate_candidates, validate_predictions
from api.services.llm_fixtures import _candidates, _predictions

TODAY = date.today()
NOW = datetime.now(timezone.utc)


def _d(days: int) -> str:
    return (TODAY + timedelta(days=days)).isoformat()


# --------------------------------------------------------------------------- world context

# Titles are written so that the LLM_MOCK fixture's evidence points share content tokens with the
# headline they cite (fixture prediction N cites ids in prompt order; see llm_fixtures._predictions).
TITLES = {
    "H1": ("Jobless claims fall to lowest level since mid-May", "Reuters"),
    "H2": ("August jobs report due Friday; economists expect modest growth", "CNBC"),
    "H3": ("Senior administration officials publicly urge Fed to lower rates", "Bloomberg"),
    "H4": ("Pentagon signs seven-year agreements with Lockheed Martin and General Dynamics to triple PAC-3 output", "Defense News"),
    "H5": ("Army launches laser weapon production with large contract award", "Breaking Defense"),
    "H6": ("Pentagon weighs cheaper interceptor competition that could delay large awards", "Reuters"),
    "H7": ("Shell's Jackdaw gas field set to be approved within weeks", "BBC Business"),
    "H8": ("Energy security remains top government priority, minister says", "Guardian"),
    "H9": ("Corridor project to study nuclear-powered container ship routes", "gCaptain"),
    "H10": ("Shipping decarbonization pressure rises as IMO sets new targets", "Reuters"),
    # unrelated to every fixture evidence point
    "H11": ("Local bakery wins regional sourdough contest", "Gazette"),
    "H12": ("Museum extends dinosaur exhibit through spring", "Gazette"),
    "H13": ("City council debates bike lane on Elm Street", "Gazette"),
    "H14": ("Rare comet visible after sunset this weekend", "Gazette"),
}


def make_headlines(ids: list[str]) -> list[Headline]:
    out = []
    for i, hid in enumerate(ids):
        title, source = TITLES[hid]
        published = (NOW - timedelta(hours=2 + i)).isoformat(timespec="seconds").replace("+00:00", "Z")
        out.append(Headline(id=hid, title=title, source=source, published=published, url=f"https://news.example/{hid.lower()}"))
    return out


def make_ctx(ids: list[str] | None = None) -> WorldContext:
    """One theme per headline so the prompt lists ids in H1..Hn order."""
    ids = ids or ["H1", "H2", "H3", "H4", "H5", "H6"]
    heads = make_headlines(ids)
    themes = [Theme(id=f"T{i + 1}", title=h.title, headline_count=1, domains=["news.example"], headline_ids=[h.id]) for i, h in enumerate(heads)]
    sources = sorted({h.source for h in heads})
    return WorldContext(
        fetched_at=NOW.isoformat(timespec="seconds"),
        window_hours=72,
        headline_count=len(heads),
        source_count=len(sources),
        sources=[SourceCount(name=s, count=sum(1 for h in heads if h.source == s)) for s in sources],
        themes=themes,
        headlines=heads,
        feeds=[FeedResult(name=s, url=f"https://{s.lower().replace(' ', '')}.example/rss", ok=True, status=200, entries=3, kept=3, ms=40) for s in sources],
        feeds_ok=len(sources),
        feeds_total=len(sources),
    )


def fixture_draft(ids: list[str] | None = None) -> PredictionsDraft:
    ids = ids or ["H1", "H2", "H3", "H4", "H5", "H6"]
    return PredictionsDraft.model_validate(_predictions(" ".join(f"[{i}]" for i in ids)))


def single(index: int) -> tuple[PredictionsDraft, PredictionDraft]:
    """A draft holding a deep copy of fixture prediction `index` (mutate the returned item freely)."""
    item = fixture_draft().predictions[index].model_copy(deep=True)
    return PredictionsDraft(predictions=[item], focus_note=""), item


@pytest.fixture
def ctx() -> WorldContext:
    return make_ctx()


# --------------------------------------------------------------------------- baseline


def test_fixture_first_two_predictions_pass_strict_validation(ctx):
    kept, dropped, violations = validate_predictions(fixture_draft(), ctx, TODAY)
    assert [p.title for p in kept] == ["FOMC holds rates at the October meeting", "Pentagon awards a second multi-year interceptor production agreement"]
    assert len(dropped) == 2 and len(violations) == 2
    # predictions 3 and 4 cite ids that wrap around to unrelated headlines in a six-headline context
    for reason in dropped:
        assert "fewer than 2 supporting evidence points" in reason
    assert violations[0].startswith("Prediction 3 ('Jackdaw gas field receives final approval'): ")
    assert violations[1].startswith("Prediction 4 ('Nuclear-powered container ship study leads to a design contract'): ")
    for p in kept:
        assert isinstance(p, Prediction)
        assert len(p.id) == 8
        assert p.validation_notes == []
        assert p.headline_overlap is not None and 0.0 <= p.headline_overlap.score <= 1.0
        assert p.probability.confidence == "medium"


def test_fixture_all_four_predictions_pass_with_matching_headlines():
    ids = [f"H{i}" for i in range(1, 11)]
    kept, dropped, _ = validate_predictions(fixture_draft(ids), make_ctx(ids), TODAY)
    assert dropped == []
    assert len(kept) == 4


# --------------------------------------------------------------------------- (a) hedged claims


@pytest.mark.parametrize("hedge", ["could", "may", "might", "likely to", "possibly"])
def test_hedged_claim_is_dropped_and_reported(ctx, hedge):
    draft, item = single(0)
    item.claim = f"The Federal Open Market Committee {hedge} leave the federal funds target range unchanged at its 2026-10-28 decision."
    kept, dropped, violations = validate_predictions(draft, ctx, TODAY)
    assert kept == []
    assert dropped == [f"FOMC holds rates at the October meeting: claim hedges with '{hedge}' — state what will happen and let the probability carry the doubt"]
    assert violations == [f"Prediction 1 ('FOMC holds rates at the October meeting'): claim hedges with '{hedge}' — state what will happen and let the probability carry the doubt"]


def test_filler_in_claim_is_fatal_but_filler_in_thesis_is_a_note(ctx):
    draft, item = single(0)
    item.claim = item.claim[:-1] + ", although the situation remains fluid."
    kept, dropped, _ = validate_predictions(draft, ctx, TODAY)
    assert kept == [] and "filler 'situation remains fluid'" in dropped[0]

    draft, item = single(0)
    item.thesis = item.thesis + " Going forward, the path is data dependent."
    kept, dropped, _ = validate_predictions(draft, ctx, TODAY)
    assert dropped == []
    assert kept[0].validation_notes == ["thesis contains filler 'going forward'"]


# --------------------------------------------------------------------------- (b) deadlines


@pytest.mark.parametrize(
    "days, expected",
    [
        (5, "sooner than"),
        (13, "sooner than"),
        (-1, "sooner than"),
        (366, "later than"),
        (400, "later than"),
    ],
)
def test_deadline_outside_14_to_365_days_is_dropped(ctx, days, expected):
    draft, item = single(0)
    item.resolution_deadline = _d(days)
    kept, dropped, violations = validate_predictions(draft, ctx, TODAY)
    assert kept == []
    assert len(dropped) == 1 and f"resolution_deadline {_d(days)} is {expected}" in dropped[0]
    assert violations[0].startswith("Prediction 1 (")


@pytest.mark.parametrize("days", [14, 100, 365])
def test_deadline_boundaries_inclusive(ctx, days):
    draft, item = single(0)
    item.resolution_deadline = _d(days)
    # signals must still fall on or before the deadline; the fixture's latest is +45d
    for s in item.signals.confirmation + item.signals.invalidation:
        s.by_when = _d(min(days, 14))
    kept, dropped, _ = validate_predictions(draft, ctx, TODAY)
    assert dropped == []
    assert kept[0].resolution_deadline == _d(days)


def test_unparseable_deadline_is_dropped(ctx):
    draft, item = single(0)
    item.resolution_deadline = "by end of Q4"
    kept, dropped, _ = validate_predictions(draft, ctx, TODAY)
    assert kept == []
    assert "resolution_deadline is not a YYYY-MM-DD date" in dropped[0]


# --------------------------------------------------------------------------- (c) estimate vs ledger


def test_estimate_recomputed_when_ledger_differs_by_more_than_three(ctx):
    draft, item = single(0)  # base 60, adjustments +8 -4 -> ledger 64
    item.probability.estimate_pct = 75
    kept, dropped, _ = validate_predictions(draft, ctx, TODAY)
    assert dropped == []
    prob = kept[0].probability
    assert prob.estimate_pct == 64
    assert prob.base_rate_pct == 60
    assert "estimate 75% did not match the ledger (60% base +4); recomputed to 64%" in kept[0].validation_notes
    assert prob.range_low_pct == 52 and prob.range_high_pct == 74


def test_estimate_within_three_points_of_ledger_is_kept(ctx):
    draft, item = single(0)
    item.probability.estimate_pct = 67  # ledger 64, diff 3
    kept, dropped, _ = validate_predictions(draft, ctx, TODAY)
    assert dropped == []
    assert kept[0].probability.estimate_pct == 67
    assert not any("did not match the ledger" in n for n in kept[0].validation_notes)


def test_range_is_widened_to_contain_the_estimate(ctx):
    draft, item = single(0)
    item.probability.range_low_pct = 70
    item.probability.range_high_pct = 60  # inverted and excludes 64
    kept, dropped, _ = validate_predictions(draft, ctx, TODAY)
    assert dropped == []
    prob = kept[0].probability
    assert (prob.range_low_pct, prob.range_high_pct) == (60, 70)
    assert prob.confidence == "high"  # width 10
    assert "range widened to contain the estimate" not in kept[0].validation_notes

    draft, item = single(0)
    item.probability.range_low_pct = 70
    item.probability.range_high_pct = 80
    kept, _, _ = validate_predictions(draft, ctx, TODAY)
    prob = kept[0].probability
    assert (prob.range_low_pct, prob.range_high_pct) == (64, 80)
    assert "range widened to contain the estimate" in kept[0].validation_notes


# --------------------------------------------------------------------------- (d) adjustment caps


def test_adjustment_points_beyond_25_are_capped(ctx):
    draft, item = single(0)
    item.probability.adjustments[1].points = -40  # "Political pressure for cuts"
    kept, dropped, _ = validate_predictions(draft, ctx, TODAY)
    assert dropped == []
    prob = kept[0].probability
    assert [a.points for a in prob.adjustments] == [8, -25]
    assert prob.estimate_pct == 43  # 60 + 8 - 25, recomputed from the capped ledger
    notes = kept[0].validation_notes
    assert "adjustment 'Political pressure for cuts' capped at -25 points" in notes
    assert "estimate 64% did not match the ledger (60% base -17); recomputed to 43%" in notes
    assert "range widened to contain the estimate" in notes
    assert prob.range_low_pct == 43 and prob.confidence == "low"


def test_positive_adjustment_capped_at_plus_25(ctx):
    draft, item = single(0)
    item.probability.adjustments[0].points = 60
    item.probability.estimate_pct = 81  # matches the capped ledger 60 + 25 - 4
    for s in item.signals.confirmation:
        s.prob_if_observed_pct = 95
    kept, dropped, _ = validate_predictions(draft, ctx, TODAY)
    assert dropped == []
    assert kept[0].probability.adjustments[0].points == 25
    assert kept[0].probability.estimate_pct == 81
    assert "adjustment 'Jobless claims at multi-month lows' capped at +25 points" in kept[0].validation_notes


def test_only_first_four_adjustments_are_kept(ctx):
    draft, item = single(0)
    extra = item.probability.adjustments[0].model_copy(update={"points": 0, "factor": "noise"})
    item.probability.adjustments = item.probability.adjustments + [extra, extra, extra]
    kept, dropped, _ = validate_predictions(draft, ctx, TODAY)
    assert dropped == []
    assert len(kept[0].probability.adjustments) == 4
    assert "only the first 4 adjustments were kept" in kept[0].validation_notes


# --------------------------------------------------------------------------- (e) evidence relevance


def test_headline_ids_without_shared_tokens_are_removed(ctx):
    draft, item = single(0)
    # H6 (interceptor competition) has nothing in common with the jobless-claims point; h1 is valid after normalization
    item.evidence.supporting[0].headline_ids = ["H6", "h1 ", "H99"]
    kept, dropped, _ = validate_predictions(draft, ctx, TODAY)
    assert dropped == []
    assert kept[0].evidence.supporting[0].headline_ids == ["H1"]
    assert [s.id for s in kept[0].sources] == ["H1", "H2", "H3"]


def test_prediction_dropped_when_fewer_than_two_supporting_points_survive(ctx):
    draft, item = single(0)
    item.evidence.supporting[1].headline_ids = ["H6"]  # jobs-report point citing the interceptor headline
    kept, dropped, violations = validate_predictions(draft, ctx, TODAY)
    assert kept == []
    assert "fewer than 2 supporting evidence points cite headlines that actually contain the point" in dropped[0]
    assert len(violations) == 1


def test_unknown_ids_alone_drop_the_point(ctx):
    draft, item = single(0)
    item.evidence.supporting[1].headline_ids = ["H42"]
    kept, dropped, _ = validate_predictions(draft, ctx, TODAY)
    assert kept == [] and "fewer than 2 supporting" in dropped[0]


def test_contrary_points_may_be_uncited_but_at_least_one_is_required(ctx):
    draft, item = single(0)
    item.evidence.contrary[0].headline_ids = []
    kept, dropped, _ = validate_predictions(draft, ctx, TODAY)
    assert dropped == []
    assert kept[0].evidence.contrary[0].headline_ids == []
    assert [s.id for s in kept[0].sources] == ["H1", "H2"]

    draft, item = single(0)
    item.evidence.contrary = []
    kept, dropped, _ = validate_predictions(draft, ctx, TODAY)
    assert kept == [] and "no contrary evidence point given" in dropped[0]


def test_evidence_point_with_filler_is_discarded(ctx):
    draft, item = single(0)
    item.evidence.supporting[0].point = "Jobless claims fell, though it remains to be seen"
    kept, dropped, _ = validate_predictions(draft, ctx, TODAY)
    assert kept == [] and "fewer than 2 supporting" in dropped[0]


# --------------------------------------------------------------------------- (f) signals


def _extra_confirmation() -> SignalDraft:
    return SignalDraft(
        signal="Fed funds futures price less than 20% odds of a cut on the morning of the decision",
        where_to_check="CME FedWatch",
        by_when=_d(50),
        prob_if_observed_pct=85,
    )


def test_confirmation_signal_not_five_points_above_estimate_is_dropped(ctx):
    draft, item = single(0)  # estimate 64
    item.signals.confirmation.append(_extra_confirmation())
    item.signals.confirmation[0].prob_if_observed_pct = 68  # needs >= 69
    kept, dropped, _ = validate_predictions(draft, ctx, TODAY)
    assert dropped == []
    conf = kept[0].signals.confirmation
    assert [s.prob_if_observed_pct for s in conf] == [75, 85]
    assert "September CPI" not in " ".join(s.signal for s in conf)
    assert "confirmation signal dropped: it would not raise the estimate (68% vs 64%)" in kept[0].validation_notes


def test_confirmation_signal_exactly_five_above_is_kept(ctx):
    draft, item = single(0)
    item.signals.confirmation[0].prob_if_observed_pct = 69
    kept, dropped, _ = validate_predictions(draft, ctx, TODAY)
    assert dropped == []
    assert kept[0].signals.confirmation[0].prob_if_observed_pct == 69


def test_invalidation_signal_not_five_points_below_estimate_is_dropped(ctx):
    draft, item = single(0)
    third = item.signals.invalidation[0].model_copy(update={"signal": "Initial jobless claims jump above 300,000 in two consecutive weeks", "prob_if_observed_pct": 20})
    item.signals.invalidation.append(third)
    item.signals.invalidation[0].prob_if_observed_pct = 60  # needs <= 59
    kept, dropped, _ = validate_predictions(draft, ctx, TODAY)
    assert dropped == []
    assert [s.prob_if_observed_pct for s in kept[0].signals.invalidation] == [25, 20]
    assert "invalidation signal dropped: it would not lower the estimate (60% vs 64%)" in kept[0].validation_notes


@pytest.mark.parametrize("bad", ["2020-01-01", "not a date", "", _d(400)])
def test_signal_with_bad_or_out_of_window_date_is_moved_to_the_deadline(ctx, bad):
    draft, item = single(0)
    item.signals.confirmation[1].by_when = bad
    kept, dropped, _ = validate_predictions(draft, ctx, TODAY)
    assert dropped == []
    moved = kept[0].signals.confirmation[1]
    assert moved.by_when == kept[0].resolution_deadline == _d(55)
    assert kept[0].signals.confirmation[0].by_when == _d(35)  # untouched
    assert "confirmation signal date moved to the deadline" in kept[0].validation_notes


def test_signal_starting_with_monitoring_verb_is_dropped_with_reason(ctx):
    draft, item = single(0)
    item.signals.confirmation.append(_extra_confirmation())
    item.signals.confirmation[0].signal = "Watch the CPI release for a hot print"
    kept, dropped, _ = validate_predictions(draft, ctx, TODAY)
    assert dropped == []
    assert [s.where_to_check for s in kept[0].signals.confirmation] == ["Federal Reserve speeches page", "CME FedWatch"]
    assert "confirmation signal dropped: signal starts with a monitoring verb; describe the observable event instead" in kept[0].validation_notes


def test_signal_with_vague_source_is_dropped_with_reason(ctx):
    draft, item = single(0)
    item.signals.confirmation.append(_extra_confirmation())
    item.signals.confirmation[1].where_to_check = "news"
    kept, dropped, _ = validate_predictions(draft, ctx, TODAY)
    assert dropped == []
    assert [s.where_to_check for s in kept[0].signals.confirmation] == ["BLS CPI release", "CME FedWatch"]
    assert "confirmation signal dropped: where_to_check must name an agency, publisher, company channel, or dataset" in kept[0].validation_notes


def test_fewer_than_two_valid_signals_per_side_is_fatal(ctx):
    draft, item = single(0)
    item.signals.invalidation = item.signals.invalidation[:1]
    kept, dropped, _ = validate_predictions(draft, ctx, TODAY)
    assert kept == []
    assert "fewer than 2 valid confirmation or invalidation signals" in dropped[0]


def test_at_most_four_signals_per_side(ctx):
    draft, item = single(0)
    item.signals.confirmation = [_extra_confirmation() for _ in range(6)]
    kept, dropped, _ = validate_predictions(draft, ctx, TODAY)
    assert dropped == []
    assert len(kept[0].signals.confirmation) == 4


# --------------------------------------------------------------------------- (g) sources


def test_sources_resolve_to_cited_headlines(ctx):
    kept, _, _ = validate_predictions(fixture_draft(), ctx, TODAY)
    by_id = {h.id: h for h in ctx.headlines}
    fomc, pentagon = kept
    assert [s.id for s in fomc.sources] == ["H1", "H2", "H3"]
    assert [s.id for s in pentagon.sources] == ["H4", "H5", "H6"]
    for src in fomc.sources + pentagon.sources:
        h = by_id[src.id]
        assert (src.title, src.source, src.url, src.published) == (h.title, h.source, h.url, h.published)


def test_sources_are_deduplicated_when_points_cite_the_same_headline(ctx):
    draft, item = single(0)
    item.evidence.supporting[1].headline_ids = ["H2", "H1"]
    item.evidence.supporting[0].headline_ids = ["H1", "H2"]
    kept, _, _ = validate_predictions(draft, ctx, TODAY)
    # jobs-report point shares nothing with H1, claims point shares nothing with H2
    assert kept[0].evidence.supporting[0].headline_ids == ["H1"]
    assert kept[0].evidence.supporting[1].headline_ids == ["H2"]
    assert [s.id for s in kept[0].sources] == ["H1", "H2", "H3"]


# --------------------------------------------------------------------------- (h) duplicates


def test_duplicate_claims_are_dropped_without_a_violation(ctx):
    draft = fixture_draft()
    first = draft.predictions[0]
    copy = first.model_copy(deep=True, update={"title": "Fed leaves rates alone in October"})
    draft.predictions = [first, copy]
    kept, dropped, violations = validate_predictions(draft, ctx, TODAY)
    assert [p.title for p in kept] == ["FOMC holds rates at the October meeting"]
    assert dropped == ["Fed leaves rates alone in October: duplicate of another prediction"]
    assert violations == []


def test_duplicate_detection_ignores_punctuation_and_case(ctx):
    draft = fixture_draft()
    first = draft.predictions[0]
    copy = first.model_copy(deep=True, update={"title": "Copy", "claim": first.claim.upper().replace(",", "")})
    draft.predictions = [first, copy]
    kept, dropped, _ = validate_predictions(draft, ctx, TODAY)
    assert len(kept) == 1 and dropped == ["Copy: duplicate of another prediction"]


# --------------------------------------------------------------------------- generate_predictions (patched LLM)


@pytest.mark.asyncio
async def test_generate_predictions_retries_once_then_keeps_strict_survivors(monkeypatch):
    ids = [f"H{i}" for i in range(1, 11)]
    context = make_ctx(ids)
    calls: list[str] = []

    async def fake_ctx(hours=72, max_age_s=600):
        return context

    async def fake_chat(system, user, model_cls, name):
        calls.append(name)
        assert model_cls is PredictionsDraft and name == "predictions"
        assert "[H1]" in user and "[H10]" in user
        draft = fixture_draft(ids)
        if len(calls) == 1:
            # first answer hedges three of the four claims, so only one survives and the engine retries once
            for item in draft.predictions[1:]:
                item.claim = item.claim.replace(" will ", " could possibly ", 1)
        else:
            assert "Your previous answer had these problems" in user
            assert "hedges with" in user
        return draft

    monkeypatch.setattr(news, "get_world_context", fake_ctx)
    monkeypatch.setattr(catalysts, "chat_json", fake_chat)
    job = Job(id="j1", kind="generate")

    predictions, summary, focus_note, dropped = await catalysts.generate_predictions(job, None)

    assert calls == ["predictions", "predictions"]  # < 3 kept with violations -> one retry
    assert len(predictions) == 4 and dropped == []
    assert [p.title for p in predictions][:2] == ["FOMC holds rates at the October meeting", "Pentagon awards a second multi-year interceptor production agreement"]
    assert focus_note == ""
    assert summary.headline_count == 10 and summary.theme_count == 10 and summary.headlines_in_prompt == 10
    assert summary.failed_feeds == []
    assert [s.key for s in job.steps] == ["context", "predict", "validate"]
    assert job.steps[-1].detail == "4 predictions kept"


def test_prompt_context_lists_ids_in_order():
    context = make_ctx([f"H{i}" for i in range(1, 11)])
    text, included = news.format_world_context_for_prompt(context, max_themes=12, per_theme=8, max_extra=90)
    assert included == 10
    assert [line.split("]")[0][1:] for line in text.splitlines() if line.startswith("[H")] == [f"H{i}" for i in range(1, 11)]


def test_mock_fixture_cites_context_ids_in_prompt_order():
    from api.prompts.catalysts import build_predict_messages
    from api.services import calendar
    from api.services.llm_fixtures import _headline_ids

    context = make_ctx([f"H{i}" for i in range(1, 11)])
    text, _ = news.format_world_context_for_prompt(context, max_themes=12, per_theme=8, max_extra=90)
    _, user = build_predict_messages(text, calendar.format_for_prompt(TODAY), None, 5, TODAY)
    assert _headline_ids(user, 12)[:10] == [f"H{i}" for i in range(1, 11)]
    draft = PredictionsDraft.model_validate(_predictions(user))
    assert draft.predictions[0].evidence.supporting[0].headline_ids == ["H1"]
    kept, _, _ = validate_predictions(draft, context, TODAY)
    assert len(kept) >= 2


@pytest.mark.asyncio
async def test_generate_predictions_falls_back_to_lenient_when_nothing_passes(monkeypatch):
    # headlines unrelated to every evidence point -> every prediction fails strict validation
    context = make_ctx(["H11", "H12", "H13", "H14"])

    async def fake_ctx(hours=72, max_age_s=600):
        return context

    async def fake_chat(system, user, model_cls, name):
        return PredictionsDraft.model_validate(_predictions(user))

    monkeypatch.setattr(news, "get_world_context", fake_ctx)
    monkeypatch.setattr(catalysts, "chat_json", fake_chat)
    job = Job(id="j2", kind="generate")

    predictions, _, _, dropped = await catalysts.generate_predictions(job, "energy")

    assert len(predictions) == 4 and dropped == []
    for p in predictions:
        assert any("fewer than 2 supporting evidence points" in n for n in p.validation_notes)
        assert p.sources == []
        assert p.evidence.supporting == []
        assert p.evidence.contrary  # uncited contrary points survive
    assert job.steps[-1].detail == "4 predictions kept"


@pytest.mark.asyncio
async def test_generate_predictions_fails_loudly_without_headlines(monkeypatch):
    empty = make_ctx(["H1"]).model_copy(update={"headlines": [], "themes": [], "headline_count": 0})

    async def fake_ctx(hours=72, max_age_s=600):
        return empty

    monkeypatch.setattr(news, "get_world_context", fake_ctx)
    with pytest.raises(RuntimeError, match="No headlines could be fetched"):
        await catalysts.generate_predictions(Job(id="j3", kind="generate"), None)


# --------------------------------------------------------------------------- validate_candidates


DIRECTORY: dict[str, TickerMatch] = {
    "LMT": TickerMatch(ticker="LMT", name="LOCKHEED MARTIN CORP", exchange="NYSE", cik=936468),
    "RTX": TickerMatch(ticker="RTX", name="RTX Corp", exchange="NYSE", cik=101829),
    "KTOS": TickerMatch(ticker="KTOS", name="KRATOS DEFENSE & SECURITY SOLUTIONS, INC.", exchange="Nasdaq", cik=1069258),
    "AVAV": TickerMatch(ticker="AVAV", name="AeroVironment Inc", exchange="Nasdaq", cik=1368622),
    "MRCY": TickerMatch(ticker="MRCY", name="MERCURY SYSTEMS INC", exchange="Nasdaq", cik=1049521),
    "HWM": TickerMatch(ticker="HWM", name="Howmet Aerospace Inc.", exchange="NYSE", cik=4281),
    "DAL": TickerMatch(ticker="DAL", name="Delta Air Lines, Inc.", exchange="NYSE", cik=27904),
    "SPY": TickerMatch(ticker="SPY", name="SPDR S&P 500 ETF TRUST", exchange="NYSE", cik=884394),
    "GLD": TickerMatch(ticker="GLD", name="SPDR GOLD TRUST", exchange="NYSE", cik=1222333),
    "SHEL": TickerMatch(ticker="SHEL", name="Shell plc", exchange="NYSE", cik=1306965),
    "TDW": TickerMatch(ticker="TDW", name="TIDEWATER INC", exchange="NYSE", cik=98222),
    "OII": TickerMatch(ticker="OII", name="OCEANEERING INTERNATIONAL INC", exchange="NYSE", cik=73756),
    "HAL": TickerMatch(ticker="HAL", name="HALLIBURTON CO", exchange="NYSE", cik=45012),
    "FTI": TickerMatch(ticker="FTI", name="TechnipFMC plc", exchange="NYSE", cik=1681459),
    "NFE": TickerMatch(ticker="NFE", name="New Fortress Energy Inc.", exchange="Nasdaq", cik=1749723),
    "XOM": TickerMatch(ticker="XOM", name="EXXON MOBIL CORP", exchange="NYSE", cik=34088),
    "OTCX": TickerMatch(ticker="OTCX", name="Pink Sheet Interceptors Inc", exchange="OTC", cik=1111),
    "NULX": TickerMatch(ticker="NULX", name="Nullex Holdings", exchange=None, cik=2222),
}


def install_fake_directory(monkeypatch: pytest.MonkeyPatch, directory: dict[str, TickerMatch] | None = None) -> None:
    """Replace the SEC lookups with an in-memory directory mirroring tickers.search's ranking rules."""
    rows = DIRECTORY if directory is None else directory

    def lookup(symbol: str) -> TickerMatch | None:
        key = tickers.normalize_symbol(symbol)
        return rows.get(key) if key else None

    def search(query: str, limit: int = 8) -> list[TickerMatch]:
        prefix = tickers.normalize_symbol(query)
        needle = (query or "").strip().lower()
        if not prefix or limit <= 0:
            return []
        us = [m for m in rows.values() if m.exchange in tickers.US_EXCHANGES]
        by_ticker = sorted((m for m in us if m.ticker.startswith(prefix)), key=lambda m: (len(m.ticker), m.ticker))
        seen = {m.ticker for m in by_ticker}
        by_name = sorted((m for m in us if m.ticker not in seen and needle in m.name.lower()), key=lambda m: (len(m.name), m.name))
        return (by_ticker + by_name)[:limit]

    monkeypatch.setattr(tickers, "lookup", lookup)
    monkeypatch.setattr(tickers, "search", search)
    monkeypatch.setattr(tickers, "ensure_loaded", lambda force=False: True)
    monkeypatch.setattr(tickers, "load_snapshot", lambda: True, raising=False)


def cand(ticker: str, name: str, **overrides) -> CandidateDraft:
    base = dict(
        ticker=ticker,
        company_name=name,
        direction="benefits",
        exposure_type="major_segment",
        segment="Missiles",
        mechanism="Interceptor volumes flow into segment revenue.",
        time_to_impact="2-4q",
        linkage="direct",
    )
    base.update(overrides)
    return CandidateDraft(**base)


def test_validate_candidates_keeps_us_listed_operating_companies(monkeypatch):
    install_fake_directory(monkeypatch)
    companies, rejected = validate_candidates([cand("lmt", "Lockheed Martin Corporation"), cand("RTX", "RTX Corporation", linkage="indirect")])
    assert rejected == []
    assert [c.ticker for c in companies] == ["LMT", "RTX"]
    lmt = companies[0]
    assert lmt.company_name == "Lockheed Martin Corp"  # SEC upper-case name is title-cased
    assert lmt.exchange == "NYSE" and lmt.replaced_from is None and lmt.quote is None
    assert lmt.segment == "Missiles" and lmt.linkage == "direct"
    assert companies[1].company_name == "RTX Corp"  # mixed-case SEC names are left alone


def test_validate_candidates_rejects_otc_and_unknown_tickers(monkeypatch):
    install_fake_directory(monkeypatch)
    companies, rejected = validate_candidates(
        [cand("OTCX", "Pink Sheet Interceptors"), cand("RHM", "Rheinmetall AG"), cand("NULX", "Nullex Holdings")]
    )
    assert companies == []
    assert [(r.ticker, r.reason) for r in rejected] == [
        ("OTCX", "not found on NYSE or Nasdaq"),
        ("RHM", "not found on NYSE or Nasdaq"),
        ("NULX", "not found on NYSE or Nasdaq"),
    ]
    assert rejected[1].company_name == "Rheinmetall AG"


def test_validate_candidates_rejects_etfs_and_trusts(monkeypatch):
    install_fake_directory(monkeypatch)
    companies, rejected = validate_candidates([cand("SPY", "SPDR S&P 500 ETF Trust"), cand("GLD", "SPDR Gold Trust", direction="harmed")])
    assert companies == []
    assert [(r.ticker, r.reason) for r in rejected] == [
        ("SPY", "fund or trust, not an operating company"),
        ("GLD", "fund or trust, not an operating company"),
    ]


def test_validate_candidates_replaces_wrong_ticker_via_search(monkeypatch):
    install_fake_directory(monkeypatch)
    # RTX is a real ticker but not Kratos; the name search finds KTOS
    companies, rejected = validate_candidates([cand("RTX", "Kratos Defense & Security Solutions", exposure_type="pure_play")])
    assert rejected == []
    assert len(companies) == 1
    ktos = companies[0]
    assert ktos.ticker == "KTOS" and ktos.replaced_from == "RTX"
    assert ktos.company_name == "Kratos Defense & Security Solutions, Inc."
    assert ktos.exchange == "Nasdaq"


def test_validate_candidates_recovers_unknown_ticker_from_name(monkeypatch):
    install_fake_directory(monkeypatch)
    companies, rejected = validate_candidates([cand("LMTX", "Lockheed Martin")])
    assert rejected == []
    assert companies[0].ticker == "LMT" and companies[0].replaced_from == "LMTX"


def test_validate_candidates_rejects_wrong_ticker_when_name_is_unsearchable(monkeypatch):
    install_fake_directory(monkeypatch)
    companies, rejected = validate_candidates([cand("LMT", "Acme Widgets")])
    assert companies == []
    assert rejected == [{"ticker": "LMT", "company_name": "Acme Widgets", "reason": "ticker belongs to LOCKHEED MARTIN CORP, not Acme Widgets"}] or [
        (r.ticker, r.reason) for r in rejected
    ] == [("LMT", "ticker belongs to LOCKHEED MARTIN CORP, not Acme Widgets")]


def test_validate_candidates_collapses_duplicates(monkeypatch):
    install_fake_directory(monkeypatch)
    companies, rejected = validate_candidates(
        [cand("LMT", "Lockheed Martin"), cand("lmt", "Lockheed Martin Corp"), cand("LMTX", "Lockheed Martin"), cand("KTOS", "Kratos Defense")]
    )
    assert rejected == []
    assert [c.ticker for c in companies] == ["LMT", "KTOS"]


def test_validate_candidates_handles_blank_ticker(monkeypatch):
    install_fake_directory(monkeypatch)
    companies, rejected = validate_candidates([cand("", "Lockheed Martin"), cand("$", "")])
    assert [c.ticker for c in companies] == ["LMT"]
    assert companies[0].replaced_from is None  # nothing to replace: the symbol was empty
    assert [(r.ticker, r.reason) for r in rejected] == [("$", "not found on NYSE or Nasdaq")]


# --------------------------------------------------------------------------- find_beneficiaries


def fake_quote(symbol: str, market_cap: float) -> Quote:
    return Quote(symbol=symbol, price=100.0, previous_close=99.0, change_pct=1.01, currency="USD", market_cap=market_cap, exchange="NYQ", as_of=NOW.isoformat(timespec="seconds"))


CAPS = {"LMT": 110e9, "RTX": 150e9, "KTOS": 5e9, "AVAV": 8e9, "MRCY": 3e9, "HWM": 60e9, "DAL": 40e9}


def interceptor_prediction() -> Prediction:
    kept, _, _ = validate_predictions(fixture_draft(), make_ctx(), TODAY)
    return kept[1]


def patch_candidates_and_quotes(monkeypatch: pytest.MonkeyPatch, caps: dict[str, float]) -> dict[str, list]:
    calls: dict[str, list] = {"chat": [], "quotes": []}

    async def fake_chat(system, user, model_cls, name):
        calls["chat"].append((name, user))
        assert model_cls is CandidatesDraft and name == "candidates"
        return CandidatesDraft.model_validate(_candidates(user))

    async def fake_quotes(symbols):
        calls["quotes"].append(list(symbols))
        return {s: fake_quote(s, caps[s]) for s in symbols if s in caps}

    monkeypatch.setattr(catalysts, "chat_json", fake_chat)
    monkeypatch.setattr(catalysts, "active_model", lambda: "mock")
    monkeypatch.setattr(market, "aget_quotes", fake_quotes)
    return calls


@pytest.mark.asyncio
async def test_find_beneficiaries_validates_sorts_and_prices(monkeypatch):
    install_fake_directory(monkeypatch)
    calls = patch_candidates_and_quotes(monkeypatch, CAPS)
    prediction = interceptor_prediction()
    job = Job(id="b1", kind="beneficiaries")

    result = await find_beneficiaries(job, prediction)

    assert len(calls["chat"]) == 1 and "interceptor" in calls["chat"][0][1].lower()
    assert calls["quotes"] == [["LMT", "RTX", "KTOS", "AVAV", "MRCY", "HWM", "DAL"]]
    # benefits before harmed, direct before indirect, pure plays first within a group (stable otherwise)
    assert [c.ticker for c in result.companies] == ["MRCY", "LMT", "RTX", "KTOS", "AVAV", "HWM", "DAL"]
    directions = [c.direction for c in result.companies]
    assert directions.index("harmed") > max(i for i, d in enumerate(directions) if d == "benefits")
    benefit = [c for c in result.companies if c.direction == "benefits"]
    assert [c.linkage for c in benefit] == ["direct", "direct", "direct", "indirect", "indirect", "indirect"]
    assert [(r.ticker, r.reason) for r in result.rejected] == [
        ("SPY", "fund or trust, not an operating company"),
        ("RHM", "not found on NYSE or Nasdaq"),
    ]
    assert all(c.quote is not None and c.quote.market_cap == CAPS[c.ticker] for c in result.companies)
    assert result.note is None
    assert result.model == "mock" and result.as_of
    assert [s.key for s in job.steps] == ["candidates", "validate_tickers", "quotes"]
    assert job.steps[1].detail == "7 US-listed, 2 dropped"
    assert job.steps[2].detail == "7/7 quotes available"


@pytest.mark.asyncio
async def test_find_beneficiaries_notes_when_fewer_than_four_us_listed(monkeypatch):
    install_fake_directory(monkeypatch, {"LMT": DIRECTORY["LMT"], "RTX": DIRECTORY["RTX"]})
    patch_candidates_and_quotes(monkeypatch, CAPS)

    result = await find_beneficiaries(Job(id="b2", kind="beneficiaries"), interceptor_prediction())

    assert [c.ticker for c in result.companies] == ["LMT", "RTX"]
    assert len(result.rejected) == 7
    assert result.note == "Only 2 US-listed matches found for this catalyst."  # large-cap note needs 3+ priced survivors


@pytest.mark.asyncio
async def test_find_beneficiaries_small_cap_present_suppresses_large_cap_note(monkeypatch):
    install_fake_directory(monkeypatch, {"LMT": DIRECTORY["LMT"], "KTOS": DIRECTORY["KTOS"]})
    patch_candidates_and_quotes(monkeypatch, CAPS)
    result = await find_beneficiaries(Job(id="b3", kind="beneficiaries"), interceptor_prediction())
    assert result.note == "Only 2 US-listed matches found for this catalyst."


@pytest.mark.asyncio
async def test_find_beneficiaries_survives_missing_quotes(monkeypatch):
    install_fake_directory(monkeypatch)
    patch_candidates_and_quotes(monkeypatch, {"LMT": 110e9})  # only one quote comes back
    job = Job(id="b4", kind="beneficiaries")
    result = await find_beneficiaries(job, interceptor_prediction())
    priced = [c.ticker for c in result.companies if c.quote is not None]
    assert priced == ["LMT"]
    assert job.steps[2].detail == "1/7 quotes available"
    # unpriced companies say nothing about size, so a single priced large cap does not trigger the note
    assert result.note is None
