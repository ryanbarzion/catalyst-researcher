"""Unit tests for api.services.quality: claim/signal lint, number matching, and date parsing."""

from __future__ import annotations

from datetime import date

import pytest

from api.services.quality import lint_claim, lint_signal, lint_text, mentions_numbers_from, numbers_in, parse_iso_date

DEFINITE_CLAIM = (
    "The Federal Open Market Committee will leave the federal funds target range unchanged "
    "at its 2026-10-28 decision."
)


# --------------------------------------------------------------------------- lint_claim


def test_lint_claim_accepts_definite_dated_claim():
    assert lint_claim(DEFINITE_CLAIM) == []


@pytest.mark.parametrize("hedge", ["could", "may", "might", "possibly", "potentially", "perhaps", "likely to"])
def test_lint_claim_rejects_hedged_wording(hedge: str):
    claim = f"The Federal Open Market Committee {hedge} leave the federal funds target range unchanged on 2026-10-28."
    violations = lint_claim(claim)
    assert len(violations) == 1
    assert violations[0].startswith("claim hedges with")
    assert f"'{hedge}'" in violations[0]


def test_lint_claim_hedge_is_case_insensitive_and_whole_word():
    assert any("hedges" in v for v in lint_claim("Regulators MAY grant final consent for the Jackdaw gas field by 2026-12-31."))
    # "mayor" and "dismay" contain "may" but are not hedges
    assert lint_claim("The mayor of Houston will sign the dismayed council's budget ordinance by 2026-11-30.") == []


@pytest.mark.parametrize(
    "phrase",
    ["remains to be seen", "situation remains fluid", "global uncertainty", "closely watched", "going forward", "time will tell"],
)
def test_lint_claim_rejects_filler_phrases(phrase: str):
    claim = f"The Treasury will raise 10-year coupon sizes at the 2026-11-04 refunding, although it {phrase}."
    violations = lint_claim(claim)
    assert any(v == f"claim contains filler '{phrase}'" for v in violations)


def test_lint_claim_filler_is_case_insensitive():
    claim = "The Treasury will raise 10-year coupon sizes at the 2026-11-04 refunding; the outcome Remains To Be Seen."
    assert any("remains to be seen" in v for v in lint_claim(claim))


@pytest.mark.parametrize("short", ["", "   ", "Rates hold.", "The Fed will hold rates in October.", "x" * 39])
def test_lint_claim_rejects_too_short(short: str):
    assert "claim is too short to be specific" in lint_claim(short)


def test_lint_claim_forty_chars_is_long_enough():
    claim = "x" * 40
    assert "claim is too short to be specific" not in lint_claim(claim)


def test_lint_claim_reports_every_problem_at_once():
    violations = lint_claim("Rates could go up, time will tell.")
    assert any("too short" in v for v in violations)
    assert any("hedges with 'could'" in v for v in violations)
    assert any("filler 'time will tell'" in v for v in violations)


def test_lint_claim_handles_none():
    assert "claim is too short to be specific" in lint_claim(None)  # type: ignore[arg-type]


@pytest.mark.xfail(
    strict=False,
    reason="quality._HEDGE only matches 'likely to'; a bare 'likely' ('will likely close') is not flagged although the prompt forbids it",
)
def test_lint_claim_rejects_bare_likely():
    claim = "The Department of Defense will likely announce a multi-year interceptor award worth at least $5 billion by 2027-03-31."
    assert any("hedges" in v for v in lint_claim(claim))


# --------------------------------------------------------------------------- lint_signal


def test_lint_signal_accepts_concrete_signal_with_agency():
    assert lint_signal("September CPI prints at or above 3.0% year over year", "BLS CPI release") == []
    assert lint_signal("A sources-sought or RFP for multi-year interceptor production is posted", "SAM.gov") == []


@pytest.mark.parametrize(
    "signal",
    [
        "Monitor the Treasury's quarterly refunding statement for coupon changes",
        "Watch Fed speeches for the phrase 'well positioned'",
        "Track weekly jobless claims against the 4-week average",
        "Keep an eye on the NSTA consent register for Jackdaw",
        "Look for a SAM.gov solicitation naming the interceptor program",
        "Pay attention to the FOMC minutes for talk of a cut",
        "  observe the IMO working group agenda for nuclear propulsion",
    ],
)
def test_lint_signal_rejects_leading_monitoring_verb(signal: str):
    violations = lint_signal(signal, "Federal Reserve press releases")
    assert violations == ["signal starts with a monitoring verb; describe the observable event instead"]


def test_lint_signal_monitoring_verb_only_counts_at_start():
    # "watch" inside the sentence is fine
    assert lint_signal("Treasury's refunding statement says it will watch demand before changing coupon sizes", "US Treasury") == []


@pytest.mark.parametrize("where", ["news", "News", "the news", "media", "headlines", "reports", "press", "internet", "online", "", "   ", None])
def test_lint_signal_rejects_vague_where_to_check(where):
    violations = lint_signal("September CPI prints at or above 3.0% year over year", where)
    assert violations == ["where_to_check must name an agency, publisher, company channel, or dataset"]


def test_lint_signal_accepts_specific_publisher_containing_news_word():
    # "Reuters news wire" is specific enough; only the bare vague words are rejected
    assert lint_signal("Reuters reports a signed interceptor production agreement", "Reuters news wire") == []


def test_lint_signal_rejects_too_short_signal():
    assert "signal is too short to be observable" in lint_signal("CPI up", "BLS")


def test_lint_signal_rejects_filler():
    violations = lint_signal("Interceptor award timing remains to be seen at the Pentagon", "Defense.gov")
    assert violations == ["signal contains filler 'remains to be seen'"]


def test_lint_signal_accumulates_all_problems():
    violations = lint_signal("Watch news", "news")
    assert "signal is too short to be observable" in violations
    assert any("monitoring verb" in v for v in violations)
    assert any("where_to_check" in v for v in violations)


# --------------------------------------------------------------------------- lint_text


def test_lint_text_reports_filler_only():
    assert lint_text("The Fed could hold rates; the situation remains fluid going forward.") == [
        "contains filler 'situation remains fluid'",
        "contains filler 'going forward'",
    ]
    assert lint_text("A hold is the path of least resistance unless payrolls deteriorate sharply.") == []
    assert lint_text("") == []
    assert lint_text(None) == []  # type: ignore[arg-type]


# --------------------------------------------------------------------------- numbers


def test_numbers_in_extracts_ints_floats_and_negatives():
    assert numbers_in("stock is -4.8% vs SPY over 3 months and 0.33 of headlines") == [-4.8, 3.0, 0.33]
    assert numbers_in("") == []
    assert numbers_in(None) == []  # type: ignore[arg-type]


def test_mentions_numbers_from_counts_values_within_tolerance():
    text = "Relative return vs SPY over 3 months is +4.8% and 0.33 of recent company headlines mention the catalyst."
    # 4.8 exact, 0.33 exact, 12.0 absent -> 2
    assert mentions_numbers_from(text, [4.8, 0.33, 12.0]) == 2
    # 4.3 is within the 0.6 default tolerance of 4.8; 5.5 is not
    assert mentions_numbers_from(text, [4.3]) == 1
    assert mentions_numbers_from(text, [5.5]) == 0
    # custom tolerance
    assert mentions_numbers_from(text, [5.5], tolerance=1.0) == 1


def test_mentions_numbers_from_ignores_sign():
    text = "The stock fell -12.4% since the first headline."
    assert mentions_numbers_from(text, [12.4]) == 1
    assert mentions_numbers_from(text, [-12.4]) == 1


def test_mentions_numbers_from_counts_each_value_once():
    text = "1m rel +2.0%, 3m rel +2.1%"
    # both found numbers sit within tolerance of 2.0 but the value is counted once
    assert mentions_numbers_from(text, [2.0]) == 1
    # each requested value is checked separately
    assert mentions_numbers_from(text, [2.0, 2.1]) == 2


def test_mentions_numbers_from_empty_inputs():
    assert mentions_numbers_from("", [1.0, 2.0]) == 0
    assert mentions_numbers_from("no digits here", []) == 0


# --------------------------------------------------------------------------- parse_iso_date


@pytest.mark.parametrize(
    "value, expected",
    [
        ("2026-09-03", date(2026, 9, 3)),
        ("2026-09-03T14:02:11Z", date(2026, 9, 3)),
        ("  2026-12-31  ", date(2026, 12, 31)),
        ("2026-02-28 extra text", date(2026, 2, 28)),
    ],
)
def test_parse_iso_date_accepts_iso_prefix(value: str, expected: date):
    assert parse_iso_date(value) == expected


@pytest.mark.parametrize(
    "value",
    [None, "", "   ", "soon", "Q4 2026", "2026-13-01", "2026-02-30", "03/09/2026", "2026-9-3", "by 2026-09-03"],
)
def test_parse_iso_date_returns_none_on_bad_input(value):
    assert parse_iso_date(value) is None


def test_parse_iso_date_coerces_non_strings():
    # str(value) is applied before slicing, so a date object round-trips
    assert parse_iso_date(date(2026, 9, 3)) == date(2026, 9, 3)  # type: ignore[arg-type]
    assert parse_iso_date(0) is None  # type: ignore[arg-type]
