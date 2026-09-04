"""In-memory background jobs with step-level progress, timeouts, and a daily cap."""

from __future__ import annotations

import asyncio
import logging
import time
import uuid
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from datetime import date, datetime, timezone
from typing import Any

from api.core.config import settings

logger = logging.getLogger(__name__)


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


@dataclass
class Step:
    key: str
    label: str
    status: str = "running"  # running | done | error
    detail: str | None = None
    started: float = field(default_factory=time.monotonic)
    seconds: float | None = None

    def finish(self, status: str = "done") -> None:
        self.status = status
        self.seconds = round(time.monotonic() - self.started, 1)

    def to_dict(self) -> dict[str, Any]:
        seconds = self.seconds if self.seconds is not None else round(time.monotonic() - self.started, 1)
        return {"key": self.key, "label": self.label, "status": self.status, "detail": self.detail, "seconds": seconds}


@dataclass
class Job:
    id: str
    kind: str
    key: str = ""  # dedupe key: same kind+key running -> reuse
    status: str = "running"  # running | done | error
    steps: list[Step] = field(default_factory=list)
    result: Any = None
    error: str | None = None
    failed_step: str | None = None
    created_at: str = field(default_factory=_now_iso)
    updated_at: str = field(default_factory=_now_iso)
    finished_monotonic: float | None = None

    def progress(self, key: str, label: str, detail: str | None = None) -> None:
        """Close the current step and start a new one."""
        if self.steps and self.steps[-1].status == "running":
            self.steps[-1].finish("done")
        self.steps.append(Step(key=key, label=label, detail=detail))
        self.updated_at = _now_iso()

    def note(self, detail: str) -> None:
        """Attach detail text to the running step without closing it."""
        if self.steps:
            self.steps[-1].detail = detail
            self.updated_at = _now_iso()

    def to_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "kind": self.kind,
            "status": self.status,
            "steps": [s.to_dict() for s in self.steps],
            "result": self.result,
            "error": self.error,
            "failed_step": self.failed_step,
            "created_at": self.created_at,
            "updated_at": self.updated_at,
        }


class DailyCapReached(RuntimeError):
    pass


class JobStore:
    """Single-process job registry. Jobs expire `ttl_s` after they finish."""

    def __init__(self, ttl_s: int = 7200, timeout_s: int = 420, max_concurrent: int = 2, max_per_day: int = 80) -> None:
        self._jobs: dict[str, Job] = {}
        self._tasks: dict[str, asyncio.Task[None]] = {}
        self.ttl_s = ttl_s
        self.timeout_s = timeout_s
        self._semaphore = asyncio.Semaphore(max_concurrent)
        self.max_per_day = max_per_day
        self._day = date.today()
        self._count_today = 0

    # ---- bookkeeping
    def get(self, job_id: str) -> Job | None:
        self._sweep()
        return self._jobs.get(job_id)

    def running(self, kind: str, key: str = "") -> Job | None:
        for job in self._jobs.values():
            if job.status == "running" and job.kind == kind and job.key == key:
                return job
        return None

    def stats(self) -> dict[str, Any]:
        self._roll_day()
        return {
            "running": sum(1 for j in self._jobs.values() if j.status == "running"),
            "today": self._count_today,
            "max_per_day": self.max_per_day,
        }

    def _roll_day(self) -> None:
        today = date.today()
        if today != self._day:
            self._day = today
            self._count_today = 0

    def _sweep(self) -> None:
        cutoff = time.monotonic() - self.ttl_s
        expired = [jid for jid, j in self._jobs.items() if j.finished_monotonic is not None and j.finished_monotonic < cutoff]
        for jid in expired:
            self._jobs.pop(jid, None)

    # ---- submit
    def submit(self, kind: str, work: Callable[[Job], Awaitable[Any]], key: str = "") -> tuple[Job, bool]:
        """Start `work(job)` in the background. Returns (job, reused) — reused when an identical job is running."""
        self._sweep()
        existing = self.running(kind, key)
        if existing is not None:
            return existing, True
        self._roll_day()
        if self._count_today >= self.max_per_day:
            raise DailyCapReached(f"Daily limit of {self.max_per_day} model runs reached; try again tomorrow or raise MAX_JOBS_PER_DAY.")
        self._count_today += 1
        job = Job(id=uuid.uuid4().hex[:12], kind=kind, key=key)
        self._jobs[job.id] = job
        self._tasks[job.id] = asyncio.create_task(self._run(job, work))
        return job, False

    async def _run(self, job: Job, work: Callable[[Job], Awaitable[Any]]) -> None:
        try:
            async with self._semaphore:
                job.result = await asyncio.wait_for(work(job), timeout=self.timeout_s)
            if job.steps and job.steps[-1].status == "running":
                job.steps[-1].finish("done")
            job.status = "done"
        except asyncio.TimeoutError:
            self._fail(job, f"Timed out after {self.timeout_s}s")
        except asyncio.CancelledError:
            self._fail(job, "Cancelled")
            raise
        except Exception as exc:  # noqa: BLE001 - every failure must reach the client
            logger.exception("job %s (%s) failed", job.id, job.kind)
            self._fail(job, (str(exc).strip() or exc.__class__.__name__)[:600])
        finally:
            job.updated_at = _now_iso()
            job.finished_monotonic = time.monotonic()
            self._tasks.pop(job.id, None)

    @staticmethod
    def _fail(job: Job, message: str) -> None:
        if job.steps and job.steps[-1].status == "running":
            job.steps[-1].finish("error")
            job.failed_step = job.steps[-1].label
        job.status = "error"
        job.error = message


job_store = JobStore(
    ttl_s=settings.job_ttl_s,
    timeout_s=settings.job_timeout_s,
    max_per_day=settings.max_jobs_per_day,
)
