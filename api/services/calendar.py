"""Known scheduled macro events, used to anchor dates in prompts.

Only events whose dates are published well in advance are listed. Edit by hand.
"""

from __future__ import annotations

from datetime import date, timedelta

# (date, label). FOMC decision days are the second day of each two-day meeting.
_EVENTS: list[tuple[date, str]] = [
    (date(2026, 9, 16), "FOMC rate decision and Summary of Economic Projections"),
    (date(2026, 10, 28), "FOMC rate decision"),
    (date(2026, 12, 9), "FOMC rate decision and Summary of Economic Projections"),
    (date(2026, 11, 3), "US midterm elections"),
]


def upcoming(months: int = 6, today: date | None = None) -> list[tuple[date, str]]:
    today = today or date.today()
    horizon = today + timedelta(days=31 * months)
    return [(d, label) for d, label in sorted(_EVENTS) if today <= d <= horizon]


def format_for_prompt(today: date | None = None) -> str:
    items = upcoming(today=today)
    if not items:
        return "No pre-scheduled macro events are listed for the horizon; use month-end windows for uncertain dates."
    lines = [f"- {d.isoformat()}: {label}" for d, label in items]
    return "\n".join(lines)
