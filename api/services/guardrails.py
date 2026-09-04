"""Research-only guardrail: detect direct trade instructions in model text."""

from __future__ import annotations

import re

_FORBIDDEN = [
    r"\b(buy|sell|short)\s+(the\s+)?(stock|shares|calls?|puts?)\s+(now|today|immediately)",
    r"\b(buy|sell)\s+[A-Z]{1,5}\s+(calls?|puts?)\s+at\s+(the\s+)?\$?\d",
    r"\bstrike\s+price\s+of\s+\$?\d+.*\b(buy|sell)\b",
    r"\bexecute\s+(a\s+)?trade\b",
    r"\bplace\s+(a\s+)?(buy|sell|limit|market)\s+order\b",
    r"\b(i|we)\s+recommend\s+(buying|selling|shorting)\b",
    r"\bstrong\s+(buy|sell)\b",
    r"\bprice\s+target\s+of\s+\$?\d",
]
_PATTERNS = [re.compile(p, re.IGNORECASE) for p in _FORBIDDEN]

DISCLAIMER = "Research only. Nothing here is a recommendation to buy or sell any security."


def contains_trade_instruction(text: str) -> bool:
    """True when text reads like a trade instruction rather than research."""
    if not text:
        return False
    return any(p.search(text) for p in _PATTERNS)


def scrub(text: str) -> str:
    """Neutralize trade-instruction phrasing while keeping the sentence readable."""
    if not text or not contains_trade_instruction(text):
        return text
    out = text
    out = re.sub(r"\b(buy|sell|short)\s+(the\s+)?(stock|shares)\s+(now|today|immediately)", "watch the stock", out, flags=re.I)
    out = re.sub(r"\b(i|we)\s+recommend\s+(buying|selling|shorting)\b", "some investors may consider", out, flags=re.I)
    out = re.sub(r"\bstrong\s+(buy|sell)\b", "notable", out, flags=re.I)
    out = re.sub(r"\bprice\s+target\s+of\s+\$?\d+(\.\d+)?", "a valuation reference point", out, flags=re.I)
    return out
