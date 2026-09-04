"""Job status payloads."""

from __future__ import annotations

from typing import Any

from pydantic import BaseModel


class JobStep(BaseModel):
    key: str
    label: str
    status: str
    detail: str | None = None
    seconds: float | None = None


class JobOut(BaseModel):
    id: str
    kind: str
    status: str
    steps: list[JobStep]
    result: Any = None
    error: str | None = None
    failed_step: str | None = None
    created_at: str
    updated_at: str


class JobAccepted(BaseModel):
    job_id: str
    kind: str
    reused: bool = False
