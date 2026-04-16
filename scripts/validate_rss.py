import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from api.services.rss import get_fallback_urls, get_feed_urls

import feedparser


def validate_url(url: str) -> tuple[bool, int, str]:
    try:
        parsed = feedparser.parse(url)
        count = len(parsed.entries or [])
        if parsed.bozo and count == 0:
            return False, 0, str(parsed.bozo_exception)
        return count > 0, count, ""
    except Exception as exc:  # pragma: no cover - defensive
        return False, 0, str(exc)


def print_group(name: str, urls: list[str]) -> int:
    print(f"\n{name}")
    if not urls:
        print("  (none configured)")
        return 0
    successes = 0
    for idx, url in enumerate(urls, start=1):
        ok, count, err = validate_url(url)
        status = "OK" if ok else "FAIL"
        detail = f"{count} items" if ok else (err or "0 items")
        print(f"  [{idx}] {status} - {url} - {detail}")
        if ok:
            successes += 1
    return successes


def main() -> int:
    primary = get_feed_urls()
    fallback = get_fallback_urls()
    total_success = 0
    total_success += print_group("Primary RSS feeds", primary)
    total_success += print_group("Fallback RSS feeds", fallback)
    print("\nSummary:")
    print(f"  successful feeds: {total_success}")
    print(f"  total feeds checked: {len(primary) + len(fallback)}")
    return 0 if total_success > 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())
