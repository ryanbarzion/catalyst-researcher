import os
import re
from collections import Counter
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from typing import Any
from urllib.parse import urlparse

import feedparser
from dateutil import parser as dateutil_parser
from dotenv import load_dotenv

load_dotenv()

_STOPWORDS = {
    "the",
    "and",
    "for",
    "with",
    "that",
    "this",
    "from",
    "into",
    "after",
    "over",
    "amid",
    "over",
    "says",
    "say",
    "new",
    "news",
    "update",
    "live",
    "will",
    "could",
    "would",
    "about",
    "their",
    "your",
    "its",
    "are",
    "has",
    "have",
    "had",
    "may",
    "more",
    "than",
    "into",
    "amid",
}


@dataclass
class RssFetchResult:
    headlines: list[dict[str, Any]] = field(default_factory=list)
    items_fetched: int = 0
    sources_used: int = 0
    errors: list[str] = field(default_factory=list)
    feeds_attempted: int = 0


@dataclass
class Theme:
    title: str
    representative_headlines: list[dict[str, Any]] = field(default_factory=list)
    urls: list[str] = field(default_factory=list)
    unique_domains: list[str] = field(default_factory=list)
    headline_count: int = 0


def get_feed_urls() -> list[str]:
    """Get RSS feed URLs from env (comma-separated)."""
    feeds = os.getenv("RSS_FEEDS", "")
    if not feeds or not feeds.strip():
        return []
    return [u.strip() for u in feeds.split(",") if u.strip()]


def get_fallback_urls() -> list[str]:
    """Get fallback RSS feed URLs from env (comma-separated)."""
    feeds = os.getenv("RSS_FALLBACK_FEEDS", "")
    if not feeds or not feeds.strip():
        return []
    return [u.strip() for u in feeds.split(",") if u.strip()]


def _fetch_from_urls(
    urls: list[str],
    max_per_feed: int,
    result: RssFetchResult,
) -> None:
    """Fetch headlines from a list of URLs, mutating result in place."""
    for url in urls:
        result.feeds_attempted += 1
        try:
            parsed = feedparser.parse(url)
            if parsed.bozo and not parsed.entries:
                result.errors.append(f"{url}: feed parse error ({parsed.bozo_exception})")
                continue
            count = 0
            for entry in parsed.entries[:max_per_feed]:
                result.headlines.append(
                    {
                        "title": entry.get("title", ""),
                        "link": entry.get("link", ""),
                        "published": entry.get("published", ""),
                    }
                )
                count += 1
            if count > 0:
                result.sources_used += 1
                result.items_fetched += count
        except Exception as exc:
            result.errors.append(f"{url}: {exc}")


def fetch_headlines(
    max_per_feed: int = 10,
    feed_urls_override: list[str] | None = None,
) -> RssFetchResult:
    """Fetch headlines from configured RSS feeds with fallback support."""
    result = RssFetchResult()
    urls = feed_urls_override if feed_urls_override is not None else get_feed_urls()
    if urls:
        _fetch_from_urls(urls, max_per_feed, result)

    if result.items_fetched == 0:
        fallback = get_fallback_urls()
        if fallback:
            _fetch_from_urls(fallback, max_per_feed, result)

    return result


def format_headlines_for_prompt(headlines: list[dict[str, Any]]) -> str:
    """Format raw headlines for injection into scanner prompt."""
    if not headlines:
        return "No sources available. Proceed cautiously and explicitly state 'No sources available' in your output."
    lines = []
    for h in headlines:
        line = f"- {h.get('title', '').strip()}"
        if h.get("link"):
            line += f" ({h['link']})"
        lines.append(line)
    return "\n".join(lines)


def _domain_from_url(url: str) -> str:
    try:
        host = (urlparse(url).netloc or "").lower().strip()
    except Exception:
        return ""
    if host.startswith("www."):
        host = host[4:]
    return host


def _tokenize_title(text: str) -> set[str]:
    tokens = set()
    for token in re.findall(r"[A-Za-z]{3,}", (text or "").lower()):
        if token in _STOPWORDS:
            continue
        tokens.add(token)
    return tokens


def _cluster_similarity(tokens_a: set[str], tokens_b: set[str]) -> float:
    if not tokens_a or not tokens_b:
        return 0.0
    overlap = len(tokens_a.intersection(tokens_b))
    return overlap / max(1, min(len(tokens_a), len(tokens_b)))


def _theme_title_from_tokens(token_counter: Counter[str], fallback: str) -> str:
    common = [token.title() for token, _ in token_counter.most_common(4)]
    if common:
        return " ".join(common[:3])
    fallback_clean = (fallback or "").strip()
    return fallback_clean[:90] if fallback_clean else "Emerging Theme"


def _split_largest_cluster(clusters: list[dict[str, Any]]) -> bool:
    largest_idx = -1
    largest_size = 0
    for idx, cluster in enumerate(clusters):
        size = len(cluster["items"])
        if size > largest_size:
            largest_size = size
            largest_idx = idx
    if largest_idx < 0 or largest_size < 2:
        return False

    cluster = clusters.pop(largest_idx)
    items = cluster["items"]
    first, second = items[::2], items[1::2]
    if not first or not second:
        return False
    clusters.append({"items": first})
    clusters.append({"items": second})
    return True


def cluster_headlines(headlines: list[dict[str, Any]]) -> list[Theme]:
    """Cluster RSS headlines into 3-10 theme groups using keyword overlap."""
    if not headlines:
        return []

    prepped = []
    for headline in headlines:
        prepped.append(
            {
                "headline": headline,
                "tokens": _tokenize_title(str(headline.get("title", ""))),
            }
        )

    clusters: list[dict[str, Any]] = []
    similarity_threshold = 0.35
    for item in prepped:
        best_idx = -1
        best_sim = 0.0
        for idx, cluster in enumerate(clusters):
            cluster_tokens: set[str] = set()
            for c_item in cluster["items"]:
                cluster_tokens |= c_item["tokens"]
            sim = _cluster_similarity(item["tokens"], cluster_tokens)
            if sim > best_sim:
                best_sim = sim
                best_idx = idx
        if best_idx >= 0 and best_sim >= similarity_threshold:
            clusters[best_idx]["items"].append(item)
        else:
            clusters.append({"items": [item]})

    target_min = min(3, len(headlines))
    while len(clusters) < target_min:
        if not _split_largest_cluster(clusters):
            break

    themes: list[Theme] = []
    for cluster in clusters:
        cluster_items = cluster["items"]
        title_tokens: Counter[str] = Counter()
        representative: list[dict[str, Any]] = []
        seen_urls: set[str] = set()
        seen_domains: set[str] = set()

        for wrapped in cluster_items:
            headline = wrapped["headline"]
            title_tokens.update(wrapped["tokens"])
            if len(representative) < 6:
                representative.append(headline)
            link = str(headline.get("link", "")).strip()
            if link:
                seen_urls.add(link)
                domain = _domain_from_url(link)
                if domain:
                    seen_domains.add(domain)

        fallback_title = str(cluster_items[0]["headline"].get("title", "")).strip() if cluster_items else ""
        theme_title = _theme_title_from_tokens(title_tokens, fallback_title)
        themes.append(
            Theme(
                title=theme_title,
                representative_headlines=representative[:6],
                urls=sorted(seen_urls),
                unique_domains=sorted(seen_domains),
                headline_count=len(cluster_items),
            )
        )

    themes.sort(key=lambda t: t.headline_count, reverse=True)
    return themes[:10]


def format_themes_for_prompt(themes: list[Theme]) -> str:
    """Format clustered themes for scanner prompt."""
    if not themes:
        return "No clustered themes available. Use cautious reasoning and cite available sources."

    blocks: list[str] = []
    for idx, theme in enumerate(themes, start=1):
        block_lines = [
            f"Theme {idx}: {theme.title}",
            f"- Headline count: {theme.headline_count}",
            f"- Unique domains: {', '.join(theme.unique_domains) if theme.unique_domains else 'none'}",
            "- Representative headlines:",
        ]
        for rep in theme.representative_headlines[:6]:
            title = str(rep.get("title", "")).strip()
            link = str(rep.get("link", "")).strip()
            if link:
                block_lines.append(f"  - {title} ({link})")
            else:
                block_lines.append(f"  - {title}")
        blocks.append("\n".join(block_lines))
    return "\n\n".join(blocks)


def _parse_published_date(published: str) -> datetime | None:
    if not published:
        return None
    try:
        return dateutil_parser.parse(published)
    except (ValueError, TypeError):
        return None


def count_headline_matches(headlines: list[dict[str, Any]], keywords: list[str]) -> int:
    """Count headlines containing any keyword (case-insensitive)."""
    if not keywords:
        return 0
    lower_kw = [k.lower() for k in keywords if k]
    count = 0
    for h in headlines:
        title = (h.get("title") or "").lower()
        if any(kw in title for kw in lower_kw):
            count += 1
    return count


def compute_headline_momentum(
    headlines: list[dict[str, Any]],
    keywords: list[str],
) -> dict[str, Any]:
    """Compute headline momentum: recent 7d matches vs total matches.

    Returns {"recent_7d": int, "total_30d": int, "momentum_ratio": float}.
    Headlines without parseable dates are counted as recent.
    """
    if not keywords:
        return {"recent_7d": 0, "total_30d": 0, "momentum_ratio": 0.0}

    lower_kw = [k.lower() for k in keywords if k]
    now = datetime.now(timezone.utc)
    cutoff_7d = now - timedelta(days=7)
    cutoff_30d = now - timedelta(days=30)

    total_30d = 0
    recent = 0
    for h in headlines:
        title = (h.get("title") or "").lower()
        if not any(kw in title for kw in lower_kw):
            continue
        pub_date = _parse_published_date(h.get("published", ""))
        if pub_date is None:
            total_30d += 1
            recent += 1
            continue
        pub_utc = pub_date.astimezone(timezone.utc)
        if pub_utc >= cutoff_30d:
            total_30d += 1
        if pub_utc >= cutoff_7d:
            recent += 1

    ratio = round(recent / max(total_30d, 1), 2)
    return {"recent_7d": recent, "total_30d": total_30d, "momentum_ratio": ratio}
