"""World context: fetch RSS feeds concurrently, normalize, dedupe, cluster into themes.

Public surface:
    DEFAULT_FEEDS
    fetch_world_context(hours=72, max_per_feed=40) -> WorldContext
    get_world_context(hours=72, max_age_s=600) -> WorldContext   (in-memory cache)
    cached_world_context() -> WorldContext | None
    cluster_themes(headlines) -> list[Theme]
    format_world_context_for_prompt(ctx, ...) -> tuple[str, int]
    google_news(query, days=30, limit=15) -> list[Headline]
    headline_tokens(title) -> set[str], jaccard(a, b) -> float
    normalize_title(s), domain_of(url), relative_age(published, now)

Clustering and formatting are pure functions so they can be tested without I/O;
the only network touch point is ``_fetch_feed_bytes`` (tests monkeypatch it).
"""

from __future__ import annotations

import asyncio
import logging
import re
import time
from collections import Counter
from collections.abc import Set as AbstractSet
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Any, Sequence
from urllib.parse import quote_plus, urlparse

import feedparser
import httpx
from dateutil import parser as dateutil_parser

from api.schemas.news import FeedResult, Headline, SourceCount, Theme, WorldContext

logger = logging.getLogger(__name__)

# --------------------------------------------------------------------------- config

DEFAULT_FEEDS: list[tuple[str, str]] = [
    ("BBC World", "https://feeds.bbci.co.uk/news/world/rss.xml"),
    ("BBC Business", "https://feeds.bbci.co.uk/news/business/rss.xml"),
    ("CNBC Top", "https://www.cnbc.com/id/100003114/device/rss/rss.html"),
    ("CNBC World", "https://www.cnbc.com/id/100727362/device/rss/rss.html"),
    ("CNBC Economy", "https://www.cnbc.com/id/20910258/device/rss/rss.html"),
    ("NYT Business", "https://rss.nytimes.com/services/xml/rss/nyt/Business.xml"),
    ("NYT World", "https://rss.nytimes.com/services/xml/rss/nyt/World.xml"),
    ("Guardian World", "https://www.theguardian.com/world/rss"),
    ("Al Jazeera", "https://www.aljazeera.com/xml/rss/all.xml"),
    ("MarketWatch Top", "https://feeds.content.dowjones.io/public/rss/mw_topstories"),
    ("MarketWatch Pulse", "https://feeds.content.dowjones.io/public/rss/mw_marketpulse"),
    ("Yahoo Finance", "https://finance.yahoo.com/news/rssindex"),
    ("Defense News", "https://www.defensenews.com/arc/outboundfeeds/rss/?outputType=xml"),
    (
        "DoD Contracts",
        "https://www.defense.gov/DesktopModules/ArticleCS/RSS.ashx?ContentType=400&Site=945&max=10",
    ),
    ("gCaptain", "https://gcaptain.com/feed/"),
    ("Fed Press", "https://www.federalreserve.gov/feeds/press_all.xml"),
    ("SEC Press", "https://www.sec.gov/news/pressreleases.rss"),
    (
        "FDA Press",
        "https://www.fda.gov/about-fda/contact-fda/stay-informed/rss-feeds/press-releases/rss.xml",
    ),
    ("Energy.gov", "https://www.energy.gov/rss.xml"),
    ("OilPrice", "https://oilprice.com/rss/main"),
    ("TechCrunch", "https://techcrunch.com/feed/"),
    ("Ars Technica", "https://feeds.arstechnica.com/arstechnica/index"),
    (
        "Google News Business",
        "https://news.google.com/rss/headlines/section/topic/BUSINESS?hl=en-US&gl=US&ceid=US:en",
    ),
    (
        "Google News World",
        "https://news.google.com/rss/headlines/section/topic/WORLD?hl=en-US&gl=US&ceid=US:en",
    ),
    (
        "Google News Technology",
        "https://news.google.com/rss/headlines/section/topic/TECHNOLOGY?hl=en-US&gl=US&ceid=US:en",
    ),
    (
        "Reuters via Google",
        "https://news.google.com/rss/search?q=site:reuters.com+when:1d&hl=en-US&gl=US&ceid=US:en",
    ),
]

USER_AGENT = "Mozilla/5.0 (compatible; catalyst-researcher)"
PER_REQUEST_TIMEOUT_S = 10.0
TOTAL_BUDGET_S = 25.0
CONCURRENCY = 12
MAX_UNDATED_PER_FEED = 10

SIMILARITY_THRESHOLD = 0.18  # Jaccard on token sets; tune here
MAX_THEMES = 20
OTHER_TITLE = "Other"

PROMPT_MAX_THEMES = 12
PROMPT_PER_THEME = 8
PROMPT_MAX_EXTRA = 40

GOOGLE_NEWS_HOST = "news.google.com"

STOPWORDS: frozenset[str] = frozenset(
    """
    the and for with that this from into than then them they their there these those
    about above across against along among around because before behind below beneath
    between beyond during except inside outside through toward towards under until upon
    within without while where when what which who whom whose why how
    are was were been being have has had having does did doing done
    can could may might must shall should will would
    not but nor yet also just only even ever still all any both each few more most
    other some such very own same too via per
    his her its our your out off own she him you who
    say says said saying tell tells told
    news live update updates report reports reported reporting amid after over new
    first year years latest breaking analysis explained explainer opinion editorial
    watch video photos photo pictures gallery podcast newsletter
    here today tonight tomorrow yesterday week weeks month months day days
    top big back down up get gets got set sets hit hits make makes made take takes
    see sees seen show shows look looks way ways thing things
    one two three four five six seven eight nine ten
    inc corp corporation ltd llc plc holdings
    """.split()
)

_WORD_RE = re.compile(r"[^\W_]+", re.UNICODE)
_WS_RE = re.compile(r"\s+")
_NON_ALNUM_RE = re.compile(r"[^0-9a-z]+")


# --------------------------------------------------------------------------- helpers


def clean_title(s: str) -> str:
    """Strip and collapse internal whitespace."""
    return _WS_RE.sub(" ", (s or "")).strip()


def normalize_title(s: str) -> str:
    """Dedupe key: lowercase, strip non-alphanumerics, collapse spaces."""
    lowered = (s or "").lower()
    return _NON_ALNUM_RE.sub(" ", lowered).strip()


def normalize_url(url: str) -> str:
    """Dedupe key for URLs: strip whitespace and fragment, drop trailing slash."""
    u = (url or "").strip()
    if "#" in u:
        u = u.split("#", 1)[0]
    return u.rstrip("/")


def domain_of(url: str) -> str:
    """Hostname of ``url`` without a leading ``www.``; '' if unparseable."""
    try:
        host = (urlparse(url or "").netloc or "").lower().strip()
    except ValueError:
        return ""
    if "@" in host:
        host = host.rsplit("@", 1)[1]
    if ":" in host:
        host = host.split(":", 1)[0]
    if host.startswith("www."):
        host = host[4:]
    return host


def to_iso(dt: datetime | None) -> str | None:
    if dt is None:
        return None
    return dt.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def from_iso(value: str | None) -> datetime | None:
    if not value:
        return None
    try:
        dt = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def relative_age(published: datetime | str | None, now: datetime) -> str:
    """'42m ago' / '2h ago' / '3d ago' / 'undated'."""
    dt = from_iso(published) if isinstance(published, str) else published
    if dt is None:
        return "undated"
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    seconds = max(0.0, (now - dt).total_seconds())
    if seconds < 3600:
        return f"{int(seconds // 60)}m ago"
    if seconds < 48 * 3600:
        return f"{int(seconds // 3600)}h ago"
    return f"{int(seconds // 86400)}d ago"


def split_publisher_suffix(title: str) -> tuple[str, str | None]:
    """Split 'Headline - Publisher' into ('Headline', 'Publisher'); (title, None) if no suffix."""
    head, sep, tail = title.rpartition(" - ")
    if sep and head.strip() and tail.strip():
        return head.strip(), tail.strip()
    return title, None


def is_google_news_url(url: str) -> bool:
    return domain_of(url) == GOOGLE_NEWS_HOST


# --------------------------------------------------------------------------- parsing


@dataclass
class _Entry:
    """Normalized feed entry before ids are assigned."""

    title: str
    url: str
    source: str
    published: datetime | None
    feed_label: str


@dataclass
class ParsedFeed:
    entries: list[_Entry]  # kept, in feed order
    total_entries: int  # entries present in the document


def _struct_to_dt(value: Any) -> datetime | None:
    if not value:
        return None
    try:
        return datetime(*value[:6], tzinfo=timezone.utc)
    except (TypeError, ValueError):
        return None


def entry_published(entry: Any) -> datetime | None:
    """published_parsed or updated_parsed as aware UTC; dateutil fallback on raw strings."""
    dt = _struct_to_dt(entry.get("published_parsed")) or _struct_to_dt(entry.get("updated_parsed"))
    if dt is not None:
        return dt
    for key in ("published", "updated"):
        raw = entry.get(key)
        if not raw:
            continue
        try:
            parsed = dateutil_parser.parse(raw)
        except (ValueError, TypeError, OverflowError):
            continue
        if parsed.tzinfo is None:
            parsed = parsed.replace(tzinfo=timezone.utc)
        return parsed.astimezone(timezone.utc)
    return None


def normalize_entry(entry: Any, feed_label: str, feed_url: str) -> _Entry | None:
    """Turn one feedparser entry into an _Entry; None if it has no usable title or link."""
    title = clean_title(str(entry.get("title") or ""))
    url = str(entry.get("link") or "").strip()
    if not title or not url:
        return None

    source = feed_label
    source_obj = entry.get("source")
    source_title = clean_title(str(source_obj.get("title") or "")) if isinstance(source_obj, dict) else ""

    if is_google_news_url(feed_url):
        title, suffix = split_publisher_suffix(title)
        source = source_title or suffix or feed_label
    elif source_title:
        head, suffix = split_publisher_suffix(title)
        if suffix and suffix.lower() == source_title.lower():
            title = head

    return _Entry(title=title, url=url, source=source, published=entry_published(entry), feed_label=feed_label)


def parse_feed(
    label: str,
    url: str,
    data: bytes,
    *,
    hours: int | None,
    max_per_feed: int,
    now: datetime,
) -> ParsedFeed:
    """Parse feed bytes into normalized entries within the time window (CPU-bound, sync).

    ``hours=None`` disables the window filter. Undated entries are kept but capped at
    ``MAX_UNDATED_PER_FEED``. Raises ValueError when the document is unparseable and empty.
    """
    parsed = feedparser.parse(data)
    if not parsed.entries:
        if getattr(parsed, "bozo", False):
            raise ValueError(f"feed parse error ({getattr(parsed, 'bozo_exception', 'unknown')})")
        return ParsedFeed(entries=[], total_entries=0)

    cutoff = now - timedelta(hours=hours) if hours is not None else None
    out: list[_Entry] = []
    undated = 0
    for raw in parsed.entries:
        if len(out) >= max_per_feed:
            break
        item = normalize_entry(raw, label, url)
        if item is None:
            continue
        if item.published is None:
            if undated >= MAX_UNDATED_PER_FEED:
                continue
            undated += 1
        elif cutoff is not None and item.published < cutoff:
            continue
        out.append(item)
    return ParsedFeed(entries=out, total_entries=len(parsed.entries))


def _sort_newest_first(entries: list[_Entry]) -> list[_Entry]:
    """Newest first; undated entries rank below every dated one, keeping their feed order."""
    return sorted(
        entries,
        key=lambda e: (e.published is None, -(e.published.timestamp() if e.published else 0.0)),
    )


def dedupe_entries(entries: list[_Entry]) -> list[_Entry]:
    """Keep the first occurrence per normalized title and per URL (input should be newest first)."""
    seen_titles: set[str] = set()
    seen_urls: set[str] = set()
    out: list[_Entry] = []
    for e in entries:
        tkey = normalize_title(e.title)
        ukey = normalize_url(e.url)
        if not tkey or tkey in seen_titles or ukey in seen_urls:
            continue
        seen_titles.add(tkey)
        seen_urls.add(ukey)
        out.append(e)
    return out


def _to_headlines(entries: list[_Entry], prefix: str) -> list[Headline]:
    return [
        Headline(id=f"{prefix}{i}", title=e.title, source=e.source, published=to_iso(e.published), url=e.url)
        for i, e in enumerate(entries, start=1)
    ]


# --------------------------------------------------------------------------- fetching


async def _fetch_feed_bytes(client: httpx.AsyncClient, url: str) -> tuple[int, bytes]:
    """Single network touch point; returns (status, body). Raises on HTTP errors. Tests monkeypatch this."""
    resp = await client.get(url)
    resp.raise_for_status()
    return resp.status_code, resp.content


def _ms_since(started: float) -> int:
    return int((time.perf_counter() - started) * 1000)


async def _fetch_one(
    client: httpx.AsyncClient,
    sem: asyncio.Semaphore,
    label: str,
    url: str,
    *,
    hours: int | None,
    max_per_feed: int,
    now: datetime,
) -> tuple[FeedResult, list[_Entry]]:
    """Fetch and parse one feed; any failure becomes a FeedResult(ok=False), never an exception."""
    started = time.perf_counter()
    status: int | None = None

    def failed(error: str) -> tuple[FeedResult, list[_Entry]]:
        return FeedResult(name=label, url=url, ok=False, status=status, error=error, ms=_ms_since(started)), []

    async with sem:
        try:
            status, data = await _fetch_feed_bytes(client, url)
            parsed = await asyncio.to_thread(
                parse_feed, label, url, data, hours=hours, max_per_feed=max_per_feed, now=now
            )
        except httpx.HTTPStatusError as exc:
            status = exc.response.status_code
            return failed(f"HTTP {status}")
        except httpx.TimeoutException:
            return failed(f"timeout after {PER_REQUEST_TIMEOUT_S:.0f}s")
        except Exception as exc:  # noqa: BLE001 - one feed must never fail the batch
            return failed(f"{type(exc).__name__}: {str(exc)[:200]}")

    result = FeedResult(
        name=label,
        url=url,
        ok=True,
        status=status,
        entries=parsed.total_entries,
        kept=len(parsed.entries),
        error=None,
        ms=_ms_since(started),
    )
    return result, parsed.entries


async def fetch_world_context(
    hours: int = 72,
    max_per_feed: int = 40,
    *,
    feeds: Sequence[tuple[str, str]] | None = None,
) -> WorldContext:
    """Fetch every feed concurrently within ``TOTAL_BUDGET_S``, normalize, dedupe, cluster.

    Feeds that miss the overall budget are cancelled and recorded as ``error="timeout"``.
    ``feeds`` overrides ``DEFAULT_FEEDS`` (used by tests).
    """
    now = datetime.now(timezone.utc)
    feed_list = list(feeds) if feeds is not None else list(DEFAULT_FEEDS)
    started = time.perf_counter()

    sem = asyncio.Semaphore(CONCURRENCY)
    feed_results: list[FeedResult] = []
    all_entries: list[_Entry] = []

    async with httpx.AsyncClient(
        timeout=PER_REQUEST_TIMEOUT_S,
        follow_redirects=True,
        headers={"User-Agent": USER_AGENT},
    ) as client:
        tasks = [
            asyncio.create_task(
                _fetch_one(client, sem, label, url, hours=hours, max_per_feed=max_per_feed, now=now),
                name=f"feed:{label}",
            )
            for label, url in feed_list
        ]
        pending: set[asyncio.Task[Any]] = set()
        if tasks:
            _, pending = await asyncio.wait(tasks, timeout=TOTAL_BUDGET_S)
        for task in pending:
            task.cancel()
        if pending:
            await asyncio.gather(*pending, return_exceptions=True)

        for (label, url), task in zip(feed_list, tasks):
            if task in pending or task.cancelled():
                feed_results.append(
                    FeedResult(name=label, url=url, ok=False, error="timeout", ms=int(TOTAL_BUDGET_S * 1000))
                )
                continue
            exc = task.exception()
            if exc is not None:
                feed_results.append(FeedResult(name=label, url=url, ok=False, error=f"{type(exc).__name__}: {exc}"))
                continue
            result, entries = task.result()
            feed_results.append(result)
            all_entries.extend(entries)

    entries = dedupe_entries(_sort_newest_first(all_entries))
    headlines = _to_headlines(entries, "H")
    themes = cluster_themes(headlines)

    counts = Counter(h.source for h in headlines)
    sources = [SourceCount(name=n, count=c) for n, c in sorted(counts.items(), key=lambda kv: (-kv[1], kv[0]))]
    feed_errors = [f"{r.name}: {r.error}" for r in feed_results if not r.ok]
    feeds_ok = sum(1 for r in feed_results if r.ok)

    logger.info(
        "world context: %d headlines from %d sources, %d themes, %d/%d feeds ok in %.1fs",
        len(headlines),
        len(sources),
        len(themes),
        feeds_ok,
        len(feed_list),
        time.perf_counter() - started,
    )
    for err in feed_errors:
        logger.warning("feed error: %s", err)

    return WorldContext(
        fetched_at=to_iso(now) or "",
        window_hours=hours,
        headline_count=len(headlines),
        source_count=len(sources),
        sources=sources,
        themes=themes,
        headlines=headlines,
        feeds=feed_results,
        feeds_ok=feeds_ok,
        feeds_total=len(feed_list),
        feed_errors=feed_errors,
    )


# --------------------------------------------------------------------------- cache

_cache: WorldContext | None = None
_fetch_locks: dict[asyncio.AbstractEventLoop, asyncio.Lock] = {}


def cached_world_context() -> WorldContext | None:
    """The last WorldContext fetched through ``get_world_context`` (for diagnostics)."""
    return _cache


def _is_fresh(ctx: WorldContext | None, hours: int, max_age_s: float, now: datetime) -> bool:
    if ctx is None or ctx.window_hours != hours:
        return False
    fetched = from_iso(ctx.fetched_at)
    return fetched is not None and (now - fetched).total_seconds() < max_age_s


def _fetch_lock() -> asyncio.Lock:
    loop = asyncio.get_running_loop()
    lock = _fetch_locks.get(loop)
    if lock is None:
        lock = _fetch_locks[loop] = asyncio.Lock()
    return lock


async def get_world_context(hours: int = 72, max_age_s: float = 600) -> WorldContext:
    """Return the cached WorldContext if fetched within ``max_age_s`` (same ``hours``), else refetch."""
    global _cache
    if _is_fresh(_cache, hours, max_age_s, datetime.now(timezone.utc)):
        return _cache  # type: ignore[return-value]
    async with _fetch_lock():
        if _is_fresh(_cache, hours, max_age_s, datetime.now(timezone.utc)):
            return _cache  # type: ignore[return-value]
        ctx = await fetch_world_context(hours=hours)
        _cache = ctx
        return ctx


# --------------------------------------------------------------------------- clustering


def _singular(word: str) -> str:
    """Crude plural folding so 'tariffs' and 'tariff' share a token."""
    if len(word) > 4 and word.endswith("ies"):
        return word[:-3] + "y"
    if len(word) > 3 and word.endswith("s") and not word.endswith(("ss", "us", "is")):
        return word[:-1]
    return word


def headline_tokens(title: str) -> set[str]:
    """Lowercase words >=3 chars minus stopwords (plural-folded), plus adjacent bigrams.

    Shared with the catalyst engine for claim/headline overlap checks.
    """
    words: list[str] = []
    for w in _WORD_RE.findall((title or "").lower()):
        if len(w) < 3 or w.isdigit() or w in STOPWORDS:
            continue
        w = _singular(w)
        if len(w) < 3 or w in STOPWORDS:
            continue
        words.append(w)
    tokens = set(words)
    tokens.update(f"{a} {b}" for a, b in zip(words, words[1:]))
    return tokens


def jaccard(a: AbstractSet[str], b: AbstractSet[str]) -> float:
    """|a ∩ b| / |a ∪ b|; 0.0 when either set is empty."""
    if not a or not b:
        return 0.0
    inter = len(a & b)
    if inter == 0:
        return 0.0
    return inter / len(a | b)


def _cluster_similarity(tokens: frozenset[str], members: list[int], token_sets: list[frozenset[str]]) -> float:
    """Single-linkage: best match to any member."""
    return max((jaccard(tokens, token_sets[m]) for m in members), default=0.0)


def greedy_clusters(token_sets: list[frozenset[str]], threshold: float = SIMILARITY_THRESHOLD) -> list[list[int]]:
    """Assign each item (in order) to the best existing cluster above ``threshold`` or start a new one."""
    clusters: list[list[int]] = []
    for i, toks in enumerate(token_sets):
        best_idx, best_sim = -1, 0.0
        if toks:
            for ci, members in enumerate(clusters):
                sim = _cluster_similarity(toks, members, token_sets)
                if sim > best_sim:
                    best_idx, best_sim = ci, sim
        if best_idx >= 0 and best_sim >= threshold:
            clusters[best_idx].append(i)
        else:
            clusters.append([i])
    return clusters


def central_member(members: list[int], token_sets: list[frozenset[str]]) -> int:
    """Member with the highest summed similarity to the others; ties go to the earliest (newest)."""
    if len(members) <= 2:
        return members[0]
    best, best_score = members[0], -1.0
    for m in members:
        score = sum(jaccard(token_sets[m], token_sets[o]) for o in members if o != m)
        if score > best_score:
            best, best_score = m, score
    return best


def cluster_themes(headlines: Sequence[Headline], threshold: float = SIMILARITY_THRESHOLD) -> list[Theme]:
    """Cluster headlines (assumed newest first) into themes titled by their most central headline.

    Clusters with a single headline are merged into an "Other" theme (only when there are at
    least two of them); themes beyond ``MAX_THEMES`` are folded into "Other" as well so every
    headline stays citable. Themes are sorted by size; "Other" is always listed last.
    """
    if not headlines:
        return []
    token_sets = [frozenset(headline_tokens(h.title)) for h in headlines]
    clusters = greedy_clusters(token_sets, threshold)
    clusters.sort(key=lambda c: (-len(c), c[0]))

    regular = [c for c in clusters if len(c) >= 2]
    singles = [c for c in clusters if len(c) < 2]
    other: list[int] = []
    if len(singles) >= 2:
        other = [i for c in singles for i in c]
    else:
        regular.extend(singles)

    if other or len(regular) > MAX_THEMES:
        limit = MAX_THEMES - 1
        for c in regular[limit:]:
            other.extend(c)
        regular = regular[:limit]

    def build(theme_id: str, members: list[int], title: str) -> Theme:
        members = sorted(members)  # index order == newest first, undated last
        ids = [headlines[i].id for i in members]
        domains = sorted({d for d in (domain_of(headlines[i].url) for i in members) if d})
        return Theme(id=theme_id, title=title, headline_count=len(members), domains=domains, headline_ids=ids)

    themes: list[Theme] = []
    for n, members in enumerate(regular, start=1):
        themes.append(build(f"T{n}", members, headlines[central_member(members, token_sets)].title))
    if other:
        themes.append(build(f"T{len(themes) + 1}", other, OTHER_TITLE))
    return themes


# --------------------------------------------------------------------------- prompt rendering


def select_prompt_headlines(
    ctx: WorldContext,
    max_themes: int = PROMPT_MAX_THEMES,
    per_theme: int = PROMPT_PER_THEME,
    max_extra: int = PROMPT_MAX_EXTRA,
) -> list[tuple[Theme, list[Headline]]]:
    """Choose which headlines the prompt shows, grouped by theme.

    The ``max_themes`` largest real themes contribute up to ``per_theme`` headlines each; the
    remaining themes and "Other" contribute at most ``max_extra`` headlines in total, dated
    ones before undated ones.
    """
    by_id = {h.id: h for h in ctx.headlines}
    themes = [t for t in ctx.themes if t.headline_ids]
    real = sorted((t for t in themes if t.title != OTHER_TITLE), key=lambda t: -t.headline_count)
    other = [t for t in themes if t.title == OTHER_TITLE]
    top, rest = real[:max_themes], real[max_themes:] + other

    blocks: list[tuple[Theme, list[Headline]]] = []
    for t in top:
        heads = [by_id[hid] for hid in t.headline_ids if hid in by_id][:per_theme]
        if heads:
            blocks.append((t, heads))

    pool = [(t, by_id[hid]) for t in rest for hid in t.headline_ids if hid in by_id]
    dated = [p for p in pool if p[1].published]
    undated = [p for p in pool if not p[1].published]
    chosen: dict[str, list[Headline]] = {}
    for t, h in (dated + undated)[: max(0, max_extra)]:
        chosen.setdefault(t.id, []).append(h)
    for t in rest:
        if t.id in chosen:
            blocks.append((t, chosen[t.id]))
    return blocks


def format_world_context_for_prompt(
    ctx: WorldContext,
    max_themes: int = PROMPT_MAX_THEMES,
    per_theme: int = PROMPT_PER_THEME,
    max_extra: int = PROMPT_MAX_EXTRA,
) -> tuple[str, int]:
    """Render themes and their headlines as prompt text; returns (text, headlines_included).

    Lines look like ``Theme T3 (7 headlines): <title>`` followed by
    ``[H12] (Reuters, 2h ago) Title``. Ids, not URLs, are how the model cites.
    """
    now = from_iso(ctx.fetched_at) or datetime.now(timezone.utc)
    blocks = select_prompt_headlines(ctx, max_themes=max_themes, per_theme=per_theme, max_extra=max_extra)

    lines: list[str] = [
        f"World context: {ctx.headline_count} headlines from {ctx.source_count} sources, "
        f"last {ctx.window_hours}h, fetched {ctx.fetched_at}."
    ]
    included = 0
    for theme, heads in blocks:
        lines.append("")
        lines.append(f"Theme {theme.id} ({theme.headline_count} headlines): {theme.title}")
        for h in heads:
            lines.append(f"[{h.id}] ({h.source}, {relative_age(h.published, now)}) {h.title}")
        included += len(heads)
        hidden = theme.headline_count - len(heads)
        if hidden > 0:
            lines.append(f"(+{hidden} more in this theme)")
    return "\n".join(lines), included


# --------------------------------------------------------------------------- google news


def google_news_url(query: str, days: int = 30) -> str:
    q = quote_plus(f"{query.strip()} when:{int(days)}d")
    return f"https://news.google.com/rss/search?q={q}&hl=en-US&gl=US&ceid=US:en"


async def google_news(query: str, days: int = 30, limit: int = 15) -> list[Headline]:
    """Search Google News RSS; ids "G1".. newest first. Returns [] on any failure."""
    url = google_news_url(query, days)
    now = datetime.now(timezone.utc)
    try:
        async with httpx.AsyncClient(
            timeout=PER_REQUEST_TIMEOUT_S,
            follow_redirects=True,
            headers={"User-Agent": USER_AGENT},
        ) as client:
            _, data = await _fetch_feed_bytes(client, url)
        parsed = await asyncio.to_thread(
            parse_feed, "Google News", url, data, hours=None, max_per_feed=max(limit * 3, limit), now=now
        )
    except Exception as exc:  # noqa: BLE001 - research must degrade, not fail
        logger.warning("google_news failed for %r: %s: %s", query, type(exc).__name__, exc)
        return []
    entries = dedupe_entries(_sort_newest_first(parsed.entries))[:limit]
    return _to_headlines(entries, "G")
