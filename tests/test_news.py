"""Tests for api.services.news: normalization, dedupe, windowing, clustering, prompt rendering.

Unit tests never touch the network: the single fetch touch point ``_fetch_feed_bytes`` is
monkeypatched to serve synthetic RSS. The one ``live`` test is opt-in via ``-m live``.
"""

from __future__ import annotations

import asyncio
import re
import time
from datetime import datetime, timedelta, timezone
from email.utils import format_datetime
from xml.sax.saxutils import escape

import pytest

from api.schemas.news import FeedResult, Headline, Theme, WorldContext
from api.services import news

NOW = datetime(2026, 9, 3, 12, 0, 0, tzinfo=timezone.utc)


# --------------------------------------------------------------------------- fixtures


def rss(items: list[dict]) -> bytes:
    """Build a minimal RSS 2.0 document. Each item: title, link, [age_h], [source]."""
    parts = ['<?xml version="1.0" encoding="UTF-8"?><rss version="2.0"><channel><title>t</title>']
    for it in items:
        parts.append("<item>")
        parts.append(f"<title>{escape(it['title'])}</title>")
        parts.append(f"<link>{escape(it['link'])}</link>")
        if "age_h" in it:
            parts.append(f"<pubDate>{format_datetime(NOW - timedelta(hours=it['age_h']))}</pubDate>")
        if "source" in it:
            parts.append(f'<source url="https://{it["source"].lower()}.com">{escape(it["source"])}</source>')
        parts.append("</item>")
    parts.append("</channel></rss>")
    return "".join(parts).encode("utf-8")


def patch_fetch(monkeypatch, responses: dict[str, bytes | Exception]) -> list[str]:
    """Route _fetch_feed_bytes by URL; a value that is an Exception is raised."""
    calls: list[str] = []

    async def fake(client, url: str) -> tuple[int, bytes]:
        calls.append(url)
        value = responses[url]
        if isinstance(value, Exception):
            raise value
        return 200, value

    monkeypatch.setattr(news, "_fetch_feed_bytes", fake)
    return calls


def freeze_now(monkeypatch) -> None:
    class _FixedDatetime(datetime):
        @classmethod
        def now(cls, tz=None):  # noqa: D102
            return NOW if tz else NOW.replace(tzinfo=None)

    monkeypatch.setattr(news, "datetime", _FixedDatetime)


def hl(i: int, title: str, url: str | None = None, age_h: float | None = 1.0, source: str = "Test") -> Headline:
    published = None if age_h is None else news.to_iso(NOW - timedelta(hours=age_h))
    return Headline(id=f"H{i}", title=title, source=source, published=published, url=url or f"https://example.com/{i}")


def build_ctx(heads: list[Headline], themes: list[Theme] | None = None) -> WorldContext:
    return WorldContext(
        fetched_at=news.to_iso(NOW) or "",
        window_hours=72,
        headline_count=len(heads),
        source_count=1,
        sources=[{"name": "Test", "count": len(heads)}],
        themes=news.cluster_themes(heads) if themes is None else themes,
        headlines=heads,
        feeds=[],
        feeds_ok=0,
        feeds_total=0,
        feed_errors=[],
    )


# --------------------------------------------------------------------------- helpers


def test_normalize_title_strips_punctuation_and_case():
    assert news.normalize_title("  Fed HOLDS rates: steady!!  ") == "fed holds rates steady"
    assert news.normalize_title("Fed holds rates steady") == news.normalize_title("fed holds rates—steady")


def test_domain_of_strips_www_and_handles_garbage():
    assert news.domain_of("https://www.reuters.com/markets/x") == "reuters.com"
    assert news.domain_of("http://feeds.bbci.co.uk:80/news") == "feeds.bbci.co.uk"
    assert news.domain_of("not a url") == ""
    assert news.domain_of("") == ""


def test_relative_age_buckets():
    assert news.relative_age(None, NOW) == "undated"
    assert news.relative_age(NOW - timedelta(minutes=42), NOW) == "42m ago"
    assert news.relative_age(NOW - timedelta(hours=2, minutes=10), NOW) == "2h ago"
    assert news.relative_age(NOW - timedelta(days=3, hours=5), NOW) == "3d ago"
    assert news.relative_age(news.to_iso(NOW - timedelta(hours=5)), NOW) == "5h ago"  # ISO string input
    assert news.relative_age(NOW + timedelta(hours=1), NOW) == "0m ago"  # future-dated clamps


def test_split_publisher_suffix():
    assert news.split_publisher_suffix("Fed holds rates - Reuters") == ("Fed holds rates", "Reuters")
    assert news.split_publisher_suffix("A - B - CNBC") == ("A - B", "CNBC")
    assert news.split_publisher_suffix("No suffix here") == ("No suffix here", None)
    assert news.split_publisher_suffix(" - Reuters") == (" - Reuters", None)


def test_headline_tokens_and_jaccard_are_public():
    toks = news.headline_tokens("Fed says it will hold rates steady after tariffs")
    assert isinstance(toks, set)
    assert "say" not in toks and "will" not in toks and "after" not in toks
    assert {"fed", "hold", "rate", "steady", "tariff"} <= toks
    assert "hold rate" in toks and "rate steady" in toks
    assert "inc" not in news.headline_tokens("GitLab Inc. Q2 2027 earnings")
    assert news.jaccard(set(), {"a"}) == 0.0
    assert news.jaccard({"a", "b"}, {"b", "c"}) == pytest.approx(1 / 3)
    assert news.jaccard(frozenset({"a"}), {"a"}) == 1.0


# --------------------------------------------------------------------------- feed parsing


GOOGLE_URL = "https://news.google.com/rss/headlines/section/topic/BUSINESS?hl=en-US&gl=US&ceid=US:en"


def test_google_news_suffix_stripped_and_source_taken_from_entry_or_suffix():
    data = rss(
        [
            {"title": "Fed holds rates steady - Reuters", "link": "https://news.google.com/rss/articles/a", "age_h": 1, "source": "Reuters"},
            {"title": "Oil jumps on supply fears - Bloomberg", "link": "https://news.google.com/rss/articles/b", "age_h": 2},
        ]
    )
    parsed = news.parse_feed("Google News Business", GOOGLE_URL, data, hours=72, max_per_feed=40, now=NOW)
    assert parsed.total_entries == 2
    assert [(e.title, e.source) for e in parsed.entries] == [
        ("Fed holds rates steady", "Reuters"),
        ("Oil jumps on supply fears", "Bloomberg"),
    ]


def test_non_google_feed_keeps_title_and_uses_feed_label():
    data = rss([{"title": "Stocks - the week ahead", "link": "https://www.bbc.co.uk/x", "age_h": 1}])
    parsed = news.parse_feed("BBC Business", "https://feeds.bbci.co.uk/news/business/rss.xml", data, hours=72, max_per_feed=40, now=NOW)
    assert parsed.entries[0].title == "Stocks - the week ahead"
    assert parsed.entries[0].source == "BBC Business"
    assert parsed.entries[0].published == NOW - timedelta(hours=1)


def test_parse_feed_window_filter_undated_cap_and_max_per_feed():
    items = [
        {"title": "fresh", "link": "https://e.com/fresh", "age_h": 1},
        {"title": "stale", "link": "https://e.com/stale", "age_h": 100},
    ]
    items += [{"title": f"undated {i}", "link": f"https://e.com/u{i}"} for i in range(15)]
    parsed = news.parse_feed("X", "https://e.com/rss", rss(items), hours=72, max_per_feed=40, now=NOW)
    titles = [e.title for e in parsed.entries]
    assert "fresh" in titles and "stale" not in titles
    assert sum(t.startswith("undated") for t in titles) == news.MAX_UNDATED_PER_FEED
    assert parsed.total_entries == 17

    capped = news.parse_feed("X", "https://e.com/rss", rss(items), hours=None, max_per_feed=3, now=NOW)
    assert [e.title for e in capped.entries] == ["fresh", "stale", "undated 0"]  # hours=None keeps stale


def test_parse_feed_raises_on_garbage_without_entries():
    with pytest.raises(ValueError):
        news.parse_feed("X", "https://e.com/rss", b"<<<not xml", hours=72, max_per_feed=40, now=NOW)


# --------------------------------------------------------------------------- fetch_world_context


FEED_A = "https://a.example/rss"
FEED_B = "https://b.example/rss"
FEED_C = "https://c.example/rss"


@pytest.mark.asyncio
async def test_fetch_world_context_dedupes_windows_orders_and_records_errors(monkeypatch):
    freeze_now(monkeypatch)
    responses = {
        FEED_A: rss(
            [
                {"title": "Fed holds rates steady", "link": "https://a.example/1", "age_h": 5},
                {"title": "Oil jumps on supply fears", "link": "https://a.example/2", "age_h": 1},
                {"title": "Ancient story", "link": "https://a.example/3", "age_h": 200},
                {"title": "Undated note", "link": "https://a.example/4"},
            ]
        ),
        FEED_B: rss(
            [
                {"title": "FED holds rates: steady!", "link": "https://b.example/1", "age_h": 6},  # older dup by title
                {"title": "Same URL different title", "link": "https://a.example/2", "age_h": 4},  # older dup by url
                {"title": "Chip maker beats estimates", "link": "https://b.example/3", "age_h": 2},
            ]
        ),
        FEED_C: RuntimeError("connection refused"),
    }
    calls = patch_fetch(monkeypatch, responses)

    ctx = await news.fetch_world_context(hours=72, feeds=[("A", FEED_A), ("B", FEED_B), ("C", FEED_C)])

    assert sorted(calls) == sorted(responses)
    assert isinstance(ctx, WorldContext)
    assert ctx.fetched_at == "2026-09-03T12:00:00Z"
    assert ctx.window_hours == 72

    titles = [h.title for h in ctx.headlines]
    assert titles == ["Oil jumps on supply fears", "Chip maker beats estimates", "Fed holds rates steady", "Undated note"]
    assert [h.id for h in ctx.headlines] == ["H1", "H2", "H3", "H4"]
    assert ctx.headlines[-1].published is None  # undated ranks below every dated headline
    assert ctx.headlines[0].published == "2026-09-03T11:00:00Z"
    assert ctx.headline_count == 4

    assert [(s.name, s.count) for s in ctx.sources] == [("A", 3), ("B", 1)]
    assert ctx.source_count == 2

    # per-feed diagnostics
    assert ctx.feeds_total == 3 and ctx.feeds_ok == 2
    by_name = {f.name: f for f in ctx.feeds}
    assert all(isinstance(f, FeedResult) for f in ctx.feeds)
    assert by_name["A"].ok and by_name["A"].status == 200 and by_name["A"].entries == 4 and by_name["A"].kept == 3
    assert by_name["B"].ok and by_name["B"].entries == 3 and by_name["B"].kept == 3
    assert not by_name["C"].ok and by_name["C"].status is None and by_name["C"].error == "RuntimeError: connection refused"
    assert all(f.ms >= 0 for f in ctx.feeds)
    assert ctx.feed_errors == ["C: RuntimeError: connection refused"]
    assert ctx.themes and all(isinstance(t, Theme) for t in ctx.themes)


@pytest.mark.asyncio
async def test_fetch_world_context_overall_budget_cancels_stragglers(monkeypatch):
    monkeypatch.setattr(news, "TOTAL_BUDGET_S", 0.2)
    cancelled: list[str] = []

    async def fake(client, url: str) -> tuple[int, bytes]:
        if url == FEED_B:
            try:
                await asyncio.sleep(5)
            except asyncio.CancelledError:
                cancelled.append(url)
                raise
        return 200, rss([{"title": "quick one", "link": "https://a.example/1", "age_h": 1}])

    monkeypatch.setattr(news, "_fetch_feed_bytes", fake)
    started = time.perf_counter()
    ctx = await news.fetch_world_context(feeds=[("A", FEED_A), ("B", FEED_B)])
    assert time.perf_counter() - started < 3
    assert cancelled == [FEED_B]
    assert ctx.headline_count == 1
    assert ctx.feeds_ok == 1 and ctx.feeds_total == 2
    slow = next(f for f in ctx.feeds if f.name == "B")
    assert slow.ok is False and slow.error == "timeout" and slow.status is None
    assert ctx.feed_errors == ["B: timeout"]


@pytest.mark.asyncio
async def test_fetch_world_context_http_error_records_status(monkeypatch):
    import httpx

    async def fake(client, url: str) -> tuple[int, bytes]:
        req = httpx.Request("GET", url)
        raise httpx.HTTPStatusError("boom", request=req, response=httpx.Response(503, request=req))

    monkeypatch.setattr(news, "_fetch_feed_bytes", fake)
    ctx = await news.fetch_world_context(feeds=[("A", FEED_A)])
    assert ctx.feeds[0].ok is False and ctx.feeds[0].status == 503 and ctx.feeds[0].error == "HTTP 503"
    assert ctx.headline_count == 0 and ctx.themes == []


def test_default_feeds_are_labeled_and_unique_and_no_env_handling():
    urls = [u for _, u in news.DEFAULT_FEEDS]
    assert len(urls) == len(set(urls)) == 26
    assert all(label and url.startswith("https://") for label, url in news.DEFAULT_FEEDS)
    assert not hasattr(news, "get_feeds")


# --------------------------------------------------------------------------- cache


@pytest.mark.asyncio
async def test_get_world_context_caches_by_age_and_window(monkeypatch):
    freeze_now(monkeypatch)
    monkeypatch.setattr(news, "_cache", None)
    calls: list[int] = []

    async def fake_fetch(hours: int = 72, max_per_feed: int = 40, *, feeds=None) -> WorldContext:
        calls.append(hours)
        ctx = build_ctx([hl(1, "Fed holds rates steady")])
        ctx.window_hours = hours
        return ctx

    monkeypatch.setattr(news, "fetch_world_context", fake_fetch)

    assert news.cached_world_context() is None
    first = await news.get_world_context()
    second = await news.get_world_context()
    assert first is second and calls == [72]
    assert news.cached_world_context() is first

    third = await news.get_world_context(hours=24)  # different window: refetch
    assert third is not first and calls == [72, 24]

    fourth = await news.get_world_context(hours=24, max_age_s=0)  # age 0 is not < 0: refetch
    assert fourth is not third and calls == [72, 24, 24]

    # concurrent callers share one fetch
    results = await asyncio.gather(*(news.get_world_context(hours=48) for _ in range(5)))
    assert calls.count(48) == 1 and all(r is results[0] for r in results)


# --------------------------------------------------------------------------- clustering


def test_related_headlines_form_one_theme_titled_by_central_headline():
    heads = [
        hl(1, "Fed holds interest rates steady, signals cuts later this year"),
        hl(2, "Fed holds interest rates steady as inflation cools"),
        hl(3, "Fed holds rates steady"),
        hl(4, "Boeing wins 737 MAX order from Ryanair"),
        hl(5, "Guardian obituary: poet dies at 91"),
    ]
    themes = news.cluster_themes(heads)
    fed = next(t for t in themes if "Fed" in t.title)
    assert set(fed.headline_ids) == {"H1", "H2", "H3"}
    assert fed.headline_count == 3
    assert fed.title == "Fed holds interest rates steady as inflation cools"  # shares most with both others
    assert fed.domains == ["example.com"]
    assert not any(hid in fed.headline_ids for hid in ("H4", "H5"))


def test_unrelated_singletons_merge_into_other_listed_last():
    heads = [
        hl(1, "Fed holds rates steady"),
        hl(2, "Fed holds rates steady as inflation cools"),
        hl(3, "Boeing wins 737 MAX order"),
        hl(4, "Ryanair passenger numbers climb"),
        hl(5, "Poet dies aged 91"),
    ]
    themes = news.cluster_themes(heads)
    assert [t.id for t in themes] == ["T1", "T2"]
    assert themes[-1].title == "Other"
    assert themes[-1].headline_ids == ["H3", "H4", "H5"]
    assert themes[0].headline_ids == ["H1", "H2"]
    assert themes[0].title == "Fed holds rates steady"  # size-2 cluster: the newer one


def test_single_lonely_headline_is_left_as_its_own_theme():
    heads = [
        hl(1, "Fed holds rates steady"),
        hl(2, "Fed holds rates steady as inflation cools"),
        hl(3, "Boeing wins 737 MAX order"),
    ]
    themes = news.cluster_themes(heads)
    assert [t.title for t in themes] == ["Fed holds rates steady", "Boeing wins 737 MAX order"]
    assert themes[1].headline_count == 1


def test_themes_sorted_by_size_and_capped_with_overflow_folded_into_other():
    heads: list[Headline] = []
    i = 1
    for n in range(25):  # 25 two-headline clusters; pairs share only their own nonsense tokens
        heads.append(hl(i, f"Zorblax{n} quorbit{n} rises"))
        i += 1
        heads.append(hl(i, f"Zorblax{n} quorbit{n} falls"))
        i += 1
    for k in range(3):  # one 3-headline cluster
        heads.append(hl(i, f"Copper prices surge on mine strike report {k}"))
        i += 1
    themes = news.cluster_themes(heads)
    assert len(themes) == news.MAX_THEMES
    assert themes[0].headline_count == 3 and themes[0].title.startswith("Copper prices")
    assert themes[-1].title == "Other"
    assert sum(t.headline_count for t in themes) == len(heads)  # nothing lost
    counts = [t.headline_count for t in themes[:-1]]
    assert counts == sorted(counts, reverse=True)


def test_cluster_themes_empty():
    assert news.cluster_themes([]) == []


# --------------------------------------------------------------------------- prompt rendering


THEME_LINE = re.compile(r"^Theme T\d+ \(\d+ headlines\): .+$")
HEAD_LINE = re.compile(r"^\[H\d+\] \([^,()]+, (\d+[mhd] ago|undated)\) .+$")


def test_format_world_context_shape_and_no_urls():
    heads = [
        hl(1, "Fed holds rates steady", source="Reuters", age_h=2),
        hl(2, "Fed holds rates steady as inflation cools", source="BBC World", age_h=5),
        hl(3, "Boeing wins 737 MAX order", source="CNBC Top", age_h=None),
        hl(4, "Poet dies aged 91", source="Guardian World", age_h=70),
    ]
    text, included = news.format_world_context_for_prompt(build_ctx(heads))
    assert included == 4
    lines = text.splitlines()
    assert lines[0].startswith("World context: 4 headlines")
    theme_lines = [l for l in lines if l.startswith("Theme ")]
    head_lines = [l for l in lines if l.startswith("[H")]
    assert len(theme_lines) == 2 and all(THEME_LINE.match(l) for l in theme_lines)
    assert len(head_lines) == 4 and all(HEAD_LINE.match(l) for l in head_lines)
    assert "[H1] (Reuters, 2h ago) Fed holds rates steady" in lines
    assert "[H3] (CNBC Top, undated) Boeing wins 737 MAX order" in lines
    assert "[H4] (Guardian World, 2d ago) Poet dies aged 91" in lines
    assert "http" not in text and "example.com" not in text


def test_format_world_context_caps_top_themes_and_extra_pool():
    heads = [hl(i, f"Copper prices surge on mine strike report {i}", age_h=i) for i in range(1, 11)]  # 10 related
    heads += [hl(i, f"Quix{i} vorn{i} lumen{i}", age_h=i) for i in range(11, 51)]  # 40 singles sharing no tokens
    ctx = build_ctx(heads)
    assert [t.headline_count for t in ctx.themes] == [10, 40] and ctx.themes[-1].title == "Other"

    text, included = news.format_world_context_for_prompt(ctx, max_themes=12, per_theme=8, max_extra=8)
    lines = text.splitlines()
    copper = [l for l in lines if "Copper prices" in l and l.startswith("[H")]
    others = [l for l in lines if l.startswith("[H") and int(l[2 : l.index("]")]) >= 11]
    assert included == 16 and len(copper) == 8 and len(others) == 8
    assert copper[0].startswith("[H1] ") and others[0].startswith("[H11] ")  # newest first in both
    assert "(+2 more in this theme)" in text and "(+32 more in this theme)" in text

    text_default, included_default = news.format_world_context_for_prompt(ctx)
    assert included_default == 8 + 40


def test_format_world_context_top12_then_extra_with_undated_last():
    # 14 real themes (sizes 15..2) + Other; T1 has 2 undated tails, T13 has an undated head.
    heads: list[Headline] = []
    themes: list[Theme] = []
    n = 1
    for t in range(1, 15):
        size = 16 - t
        ids: list[str] = []
        for k in range(size):
            undated = (t == 1 and k >= size - 2) or (t == 13 and k == size - 1)
            heads.append(hl(n, f"theme {t} story {k}", age_h=None if undated else k + 1))
            ids.append(f"H{n}")
            n += 1
        themes.append(Theme(id=f"T{t}", title=f"theme {t} story 0", headline_count=size, headline_ids=ids))
    other_ids: list[str] = []
    for k in range(5):
        heads.append(hl(n, f"other story {k}", age_h=k + 1))
        other_ids.append(f"H{n}")
        n += 1
    themes.append(Theme(id="T15", title="Other", headline_count=5, headline_ids=other_ids))
    ctx = build_ctx(heads, themes)

    # Top 12 themes (sizes 15..4) capped at 8 each: 8*8 + (7+6+5+4) = 86 lines.
    top_lines = 8 * 8 + (7 + 6 + 5 + 4)
    text, included = news.format_world_context_for_prompt(ctx, max_themes=12, per_theme=8, max_extra=6)
    lines = text.splitlines()
    theme_ids = [l.split()[1] for l in lines if l.startswith("Theme ")]
    assert theme_ids == [f"T{t}" for t in range(1, 13)] + ["T13", "T14", "T15"]
    assert included == top_lines + 6
    t1_lines = [l for l in lines if l.startswith("[H") and "theme 1 story" in l]
    assert len(t1_lines) == 8 and all("undated" not in l for l in t1_lines)  # dated ones come first
    # extra pool: 6 lines drawn dated-first across T13 (2 dated + 1 undated), T14 (2 dated), Other (5)
    extra = [l for l in lines if l.startswith("[H") and ("theme 13" in l or "theme 14" in l or "other story" in l)]
    assert len(extra) == 6 and all("undated" not in l for l in extra)
    assert sum("theme 13" in l for l in extra) == 2 and sum("theme 14" in l for l in extra) == 2 and sum("other story" in l for l in extra) == 2

    # A bigger extra pool admits the undated T13 headline, but only after every dated one (9 dated + 1 undated).
    text2, included2 = news.format_world_context_for_prompt(ctx, max_themes=12, per_theme=8, max_extra=11)
    lines2 = text2.splitlines()
    assert included2 == top_lines + 10
    t13 = [l for l in lines2 if l.startswith("[H") and "theme 13" in l]
    assert len(t13) == 3 and "undated" in t13[-1] and all("undated" not in l for l in t13[:-1])


# --------------------------------------------------------------------------- google news


def test_google_news_url_encodes_query_and_window():
    url = news.google_news_url('"Boeing" tariffs', days=14)
    assert url == "https://news.google.com/rss/search?q=%22Boeing%22+tariffs+when%3A14d&hl=en-US&gl=US&ceid=US:en"


@pytest.mark.asyncio
async def test_google_news_parses_and_limits(monkeypatch):
    freeze_now(monkeypatch)
    url = news.google_news_url("Boeing", days=30)
    items = [
        {"title": f"Boeing story {i} - Publisher{i}", "link": f"https://news.google.com/rss/articles/{i}", "age_h": i, "source": f"Publisher{i}"}
        for i in range(5, 0, -1)
    ]
    patch_fetch(monkeypatch, {url: rss(items)})
    heads = await news.google_news("Boeing", days=30, limit=3)
    assert [h.id for h in heads] == ["G1", "G2", "G3"]
    assert [h.title for h in heads] == ["Boeing story 1", "Boeing story 2", "Boeing story 3"]  # newest first
    assert heads[0].source == "Publisher1"
    assert heads[0].url.startswith("https://news.google.com/rss/articles/")


@pytest.mark.asyncio
async def test_google_news_returns_empty_on_failure(monkeypatch):
    async def boom(client, url: str) -> tuple[int, bytes]:
        raise TimeoutError("slow")

    monkeypatch.setattr(news, "_fetch_feed_bytes", boom)
    assert await news.google_news("anything") == []


# --------------------------------------------------------------------------- live


@pytest.mark.live
@pytest.mark.asyncio
async def test_live_fetch_world_context():
    started = time.perf_counter()
    ctx = await news.fetch_world_context()
    elapsed = time.perf_counter() - started
    print(
        f"\nlive fetch: {ctx.headline_count} headlines, {ctx.source_count} sources, {len(ctx.themes)} themes, "
        f"{ctx.feeds_ok}/{ctx.feeds_total} feeds ok, {elapsed:.1f}s"
    )
    for err in ctx.feed_errors:
        print(f"  feed error: {err}")
    slowest = sorted(ctx.feeds, key=lambda f: -f.ms)[:3]
    print("  slowest feeds:", ", ".join(f"{f.name} {f.ms}ms" for f in slowest))
    for t in ctx.themes[:8]:
        print(f"  {t.id} ({t.headline_count}): {t.title}")
    text, included = news.format_world_context_for_prompt(ctx)
    print(f"  prompt: {included} headlines, {len(text)} chars")
    assert ctx.headline_count > 100
    assert ctx.source_count > 10
    assert ctx.feeds_total == len(news.DEFAULT_FEEDS)
