"""
Safety guardrails for research-only compliance.
- No direct trade instructions
- Require risks/invalidation
- No invented sources
"""

import re
from typing import Any


FORBIDDEN_PATTERNS = [
    r"buy\s+\w+\s+call\s+at\s+strike",
    r"buy\s+\w+\s+put\s+at\s+strike",
    r"sell\s+\w+\s+call\s+at\s+strike",
    r"sell\s+\w+\s+put\s+at\s+strike",
    r"buy\s+\w+\s+now",
    r"execute\s+(a\s+)?trade",
    r"place\s+(a\s+)?(buy|sell)\s+order",
    r"recommend\s+(buying|selling)\s+\w+\s+(call|put)",
]


def contains_forbidden_trade_instruction(text: str) -> bool:
    """Check if text contains direct trade instructions."""
    if not text:
        return False
    lower = text.lower()
    for pattern in FORBIDDEN_PATTERNS:
        if re.search(pattern, lower, re.IGNORECASE):
            return True
    return False


def sanitize_research_output(report_md: str) -> str:
    """
    Sanitize research output. If forbidden content detected, append disclaimer.
    Does not strip content (to preserve structure) but adds warning if needed.
    """
    if contains_forbidden_trade_instruction(report_md):
        disclaimer = "\n\n---\n**Disclaimer:** This report is for research only. Do not interpret any content as trade recommendations."
        if disclaimer not in report_md:
            report_md = report_md + disclaimer
    return report_md


def validate_scan_idea(idea: dict[str, Any]) -> dict[str, Any]:
    """Validate and sanitize a scan idea payload."""
    if not idea.get("risks") and not idea.get("risks_invalidation"):
        idea["risks"] = "Risks not specified. Conduct your own due diligence."

    sources = idea.get("sources", [])
    if not isinstance(sources, list):
        idea["sources"] = ["No sources available"]
    elif not sources:
        idea["sources"] = ["No sources available"]

    return idea

