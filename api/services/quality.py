"""Text lint for model output: hedged claims, filler, non-observable signals."""

from __future__ import annotations

import re
from datetime import date

_HEDGE = re.compile(r"\b(could|may|might|possibly|potentially|perhaps|probably|likely to|likely|is expected to|are expected to)\b", re.I)
_FILLER = [
    "remains to be seen",
    "situation remains fluid",
    "various factors",
    "market conditions",
    "subject to uncertainty",
    "depends on many factors",
    "global uncertainty",
    "geopolitical uncertainty",
    "policy uncertainty",
    "closely watched",
    "time will tell",
    "it is unclear",
    "going forward",
]
_SIGNAL_VERB = re.compile(r"^\s*(monitor|watch|track|observe|follow|keep an eye|look for|pay attention)\b", re.I)
_VAGUE_SOURCE = re.compile(r"^\s*(news|media|the news|headlines|reports|press|internet|online)\s*$", re.I)


def lint_claim(text: str) -> list[str]:
    """Violations for a prediction claim: must be definite, specific, and not filler."""
    out: list[str] = []
    clean = (text or "").strip()
    if len(clean) < 40:
        out.append("claim is too short to be specific")
    hedge = _HEDGE.search(clean)
    if hedge:
        out.append(f"claim hedges with '{hedge.group(0)}' — state what will happen and let the probability carry the doubt")
    lowered = clean.lower()
    for phrase in _FILLER:
        if phrase in lowered:
            out.append(f"claim contains filler '{phrase}'")
    return out


def lint_signal(signal: str, where_to_check: str) -> list[str]:
    """Violations for a confirmation/invalidation signal."""
    out: list[str] = []
    clean = (signal or "").strip()
    if len(clean) < 20:
        out.append("signal is too short to be observable")
    if _SIGNAL_VERB.match(clean):
        out.append("signal starts with a monitoring verb; describe the observable event instead")
    lowered = clean.lower()
    for phrase in _FILLER:
        if phrase in lowered:
            out.append(f"signal contains filler '{phrase}'")
    if not (where_to_check or "").strip() or _VAGUE_SOURCE.match(where_to_check or ""):
        out.append("where_to_check must name an agency, publisher, company channel, or dataset")
    return out


def lint_text(text: str) -> list[str]:
    """Filler-only lint for prose fields."""
    lowered = (text or "").lower()
    return [f"contains filler '{p}'" for p in _FILLER if p in lowered]


def parse_iso_date(value: str | None) -> date | None:
    if not value:
        return None
    try:
        return date.fromisoformat(str(value).strip()[:10])
    except ValueError:
        return None


_NUMBER = re.compile(r"-?\d+(?:\.\d+)?")


def numbers_in(text: str) -> list[float]:
    return [float(n) for n in _NUMBER.findall(text or "")]


def mentions_numbers_from(text: str, values: list[float], tolerance: float = 0.6) -> int:
    """How many of `values` appear (within tolerance) as numbers in `text`."""
    found = numbers_in(text)
    hits = 0
    for value in values:
        if any(abs(abs(f) - abs(value)) <= tolerance for f in found):
            hits += 1
    return hits
