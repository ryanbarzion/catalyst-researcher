"""Anonymous per-browser ownership of watchlist rows.

The web app generates a random id once per browser and sends it as `X-Owner`. Rows are scoped
to that id so visitors see only their own list. No header means the shared "public" owner.
"""

from __future__ import annotations

import re

from fastapi import Header

PUBLIC = "public"
_VALID = re.compile(r"^[A-Za-z0-9_-]{8,64}$")


def owner_id(x_owner: str | None = Header(default=None)) -> str:
    """FastAPI dependency: the caller's owner id, validated, defaulting to the shared owner."""
    if x_owner and _VALID.match(x_owner.strip()):
        return x_owner.strip()
    return PUBLIC
