"""Tests for api.core.jobs: step bookkeeping, failures, timeouts, dedupe, the daily cap, and expiry."""

from __future__ import annotations

import asyncio
import time

import pytest

from api.core.jobs import DailyCapReached, Job, JobStore, Step
from api.schemas.jobs import JobOut


async def wait_done(job: Job, timeout: float = 5.0) -> Job:
    deadline = time.monotonic() + timeout
    while job.status == "running" and time.monotonic() < deadline:
        await asyncio.sleep(0.01)
    assert job.status != "running", f"job did not finish within {timeout}s: {job.to_dict()}"
    return job


def store(**kwargs) -> JobStore:
    defaults = dict(ttl_s=60, timeout_s=5, max_concurrent=2, max_per_day=10)
    defaults.update(kwargs)
    return JobStore(**defaults)


# --------------------------------------------------------------------------- Job / Step


def test_progress_closes_previous_step_and_starts_a_new_one():
    job = Job(id="j", kind="k")
    assert job.status == "running" and job.steps == []
    job.progress("a", "Step A", "detail a")
    assert [(s.key, s.label, s.status, s.detail) for s in job.steps] == [("a", "Step A", "running", "detail a")]
    job.progress("b", "Step B")
    assert [s.status for s in job.steps] == ["done", "running"]
    assert isinstance(job.steps[0].seconds, float) and job.steps[0].seconds >= 0
    assert job.steps[1].seconds is None  # still running


def test_note_updates_the_running_step_detail_only():
    job = Job(id="j", kind="k")
    job.note("ignored: no steps yet")
    assert job.steps == []
    job.progress("a", "Step A")
    before = job.updated_at
    job.note("412 headlines from 21 sources")
    assert job.steps[-1].detail == "412 headlines from 21 sources"
    assert job.steps[-1].status == "running"
    assert job.updated_at >= before
    job.progress("b", "Step B")
    job.note("second")
    assert [s.detail for s in job.steps] == ["412 headlines from 21 sources", "second"]


def test_to_dict_reports_elapsed_seconds_for_a_running_step():
    step = Step(key="a", label="A")
    d = step.to_dict()
    assert d["status"] == "running" and d["seconds"] >= 0
    step.finish()
    assert step.status == "done" and step.to_dict()["seconds"] == step.seconds


def test_job_to_dict_matches_the_api_schema():
    job = Job(id="abc", kind="generate", key="focus")
    job.progress("a", "A")
    data = job.to_dict()
    assert set(data) == {"id", "kind", "status", "steps", "result", "error", "failed_step", "created_at", "updated_at"}
    assert "key" not in data  # dedupe key is internal
    out = JobOut.model_validate(data)
    assert out.id == "abc" and out.steps[0].key == "a" and out.result is None


# --------------------------------------------------------------------------- JobStore.submit


@pytest.mark.asyncio
async def test_submit_runs_work_and_records_steps():
    s = store()

    async def work(job: Job) -> dict:
        job.progress("context", "Fetching world context")
        await asyncio.sleep(0.02)
        job.note("3 headlines")
        job.progress("predict", "Asking the model")
        await asyncio.sleep(0.02)
        return {"ok": True}

    job, reused = s.submit("generate", work, key="")
    assert reused is False
    assert job.status == "running" and job.kind == "generate" and len(job.id) == 12
    assert s.get(job.id) is job
    assert s.running("generate") is job

    await wait_done(job)

    assert job.status == "done"
    assert job.result == {"ok": True}
    assert job.error is None and job.failed_step is None
    assert [s_.key for s_ in job.steps] == ["context", "predict"]
    assert all(s_.status == "done" for s_ in job.steps)
    assert all(isinstance(s_.seconds, float) and s_.seconds >= 0 for s_ in job.steps)
    assert job.steps[0].detail == "3 headlines"
    assert job.finished_monotonic is not None
    assert s.running("generate") is None
    assert s.stats() == {"running": 0, "today": 1, "max_per_day": 10}


@pytest.mark.asyncio
async def test_work_without_steps_still_completes():
    s = store()

    async def work(job: Job) -> str:
        return "plain"

    job, _ = s.submit("k", work)
    await wait_done(job)
    assert job.status == "done" and job.result == "plain" and job.steps == []


@pytest.mark.asyncio
async def test_exception_sets_error_message_and_failed_step():
    s = store()

    async def work(job: Job) -> None:
        job.progress("context", "Fetching world context")
        job.progress("predict", "Asking the model for predictions")
        raise ValueError("  Model API error 500: upstream down  ")

    job, _ = s.submit("generate", work)
    await wait_done(job)

    assert job.status == "error"
    assert job.error == "Model API error 500: upstream down"
    assert job.failed_step == "Asking the model for predictions"
    assert [st.status for st in job.steps] == ["done", "error"]
    assert job.result is None
    assert job.steps[-1].seconds is not None


@pytest.mark.asyncio
async def test_exception_without_message_uses_the_class_name():
    s = store()

    async def work(job: Job) -> None:
        raise KeyError()

    job, _ = s.submit("k", work)
    await wait_done(job)
    assert job.status == "error" and job.error == "KeyError"
    assert job.failed_step is None  # no step was running


@pytest.mark.asyncio
async def test_error_message_is_truncated_to_600_chars():
    s = store()

    async def work(job: Job) -> None:
        raise RuntimeError("x" * 2000)

    job, _ = s.submit("k", work)
    await wait_done(job)
    assert job.error == "x" * 600


@pytest.mark.asyncio
async def test_timeout_marks_job_as_timed_out():
    s = store(timeout_s=0.2)

    async def work(job: Job) -> None:
        job.progress("predict", "Asking the model")
        await asyncio.sleep(1.0)

    started = time.monotonic()
    job, _ = s.submit("generate", work)
    await wait_done(job, timeout=3.0)

    assert time.monotonic() - started < 1.0  # it did not wait for the full sleep
    assert job.status == "error"
    assert job.error == "Timed out after 0.2s"
    assert job.error.startswith("Timed out")
    assert job.failed_step == "Asking the model"
    assert job.steps[-1].status == "error"


@pytest.mark.asyncio
async def test_cancelled_task_is_reported():
    s = store()

    async def work(job: Job) -> None:
        job.progress("a", "Sleeping")
        await asyncio.sleep(5)

    job, _ = s.submit("k", work)
    await asyncio.sleep(0.02)
    s._tasks[job.id].cancel()
    await wait_done(job)
    assert job.status == "error" and job.error == "Cancelled" and job.failed_step == "Sleeping"


# --------------------------------------------------------------------------- dedupe / cap / expiry


@pytest.mark.asyncio
async def test_submit_reuses_a_running_job_with_the_same_kind_and_key():
    s = store()
    release = asyncio.Event()

    async def work(job: Job) -> str:
        await release.wait()
        return "done"

    first, reused1 = s.submit("beneficiaries", work, key="7:abc")
    second, reused2 = s.submit("beneficiaries", work, key="7:abc")
    other_key, reused3 = s.submit("beneficiaries", work, key="7:xyz")
    other_kind, reused4 = s.submit("research", work, key="7:abc")

    assert reused1 is False and reused2 is True
    assert second is first
    assert reused3 is False and other_key is not first
    assert reused4 is False and other_kind is not first
    assert s.stats()["running"] == 3 and s.stats()["today"] == 3  # the reused submit did not count

    release.set()
    await wait_done(first)
    await wait_done(other_key)
    await wait_done(other_kind)

    # once finished, the same kind+key starts a fresh job
    third, reused5 = s.submit("beneficiaries", work, key="7:abc")
    assert reused5 is False and third is not first
    await wait_done(third)


@pytest.mark.asyncio
async def test_daily_cap_raises_after_max_per_day_submissions():
    s = store(max_per_day=2)

    async def work(job: Job) -> None:
        return None

    a, _ = s.submit("k", work, key="1")
    b, _ = s.submit("k", work, key="2")
    with pytest.raises(DailyCapReached, match="Daily limit of 2 model runs reached"):
        s.submit("k", work, key="3")
    await wait_done(a)
    await wait_done(b)
    # finishing does not free the quota; only a new day does
    with pytest.raises(DailyCapReached):
        s.submit("k", work, key="4")
    assert s.stats()["today"] == 2 and s.stats()["max_per_day"] == 2


@pytest.mark.asyncio
async def test_daily_cap_does_not_block_reuse_of_a_running_job():
    s = store(max_per_day=1)
    release = asyncio.Event()

    async def work(job: Job) -> None:
        await release.wait()

    a, _ = s.submit("k", work, key="same")
    b, reused = s.submit("k", work, key="same")
    assert reused is True and b is a
    with pytest.raises(DailyCapReached):
        s.submit("k", work, key="other")
    release.set()
    await wait_done(a)


@pytest.mark.asyncio
async def test_daily_count_resets_on_a_new_day(monkeypatch):
    from datetime import date, timedelta

    s = store(max_per_day=1)

    async def work(job: Job) -> None:
        return None

    a, _ = s.submit("k", work, key="1")
    await wait_done(a)
    with pytest.raises(DailyCapReached):
        s.submit("k", work, key="2")

    s._day = date.today() - timedelta(days=1)  # pretend the store was created yesterday
    b, _ = s.submit("k", work, key="2")
    await wait_done(b)
    assert s.stats()["today"] == 1


@pytest.mark.asyncio
async def test_finished_jobs_expire_after_ttl():
    s = store(ttl_s=0)

    async def work(job: Job) -> int:
        return 1

    job, _ = s.submit("k", work)
    await wait_done(job)
    await asyncio.sleep(0.05)
    assert s.get(job.id) is None
    assert s.get("nope") is None


@pytest.mark.asyncio
async def test_running_jobs_are_never_swept():
    s = store(ttl_s=0)
    release = asyncio.Event()

    async def work(job: Job) -> None:
        await release.wait()

    job, _ = s.submit("k", work)
    await asyncio.sleep(0.05)
    assert s.get(job.id) is job
    release.set()
    await wait_done(job)


@pytest.mark.asyncio
async def test_max_concurrent_serializes_work():
    s = store(max_concurrent=1)
    order: list[tuple[str, float]] = []

    def make(name: str):
        async def work(job: Job) -> None:
            order.append((f"{name}-start", time.monotonic()))
            await asyncio.sleep(0.05)
            order.append((f"{name}-end", time.monotonic()))

        return work

    a, _ = s.submit("k", make("a"), key="a")
    b, _ = s.submit("k", make("b"), key="b")
    await wait_done(a)
    await wait_done(b)
    names = [n for n, _ in order]
    assert names == ["a-start", "a-end", "b-start", "b-end"]
