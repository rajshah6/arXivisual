"""Repairs run on their own task queue, so they cannot starve ingest.

Production, 2026-12-14: a paper sat at "Queued for processing" (progress 0,
ingest not started) while the worker was healthy and finishing other papers.
The pipeline queue had 2 slots per replica, shared by every pipeline activity,
and the visual-QA repair pass schedules one up-to-18-minute LLM activity per
flagged video, all at once. One paper's repairs could hold every slot, and a
new paper's one-minute ingest waited behind them.

These tests run the workflow's own code with Temporal's calls replaced by
recorders (the dev server is not available in CI), and build the real worker
set-up with a recording Worker class.
"""

from __future__ import annotations

import asyncio

import pytest

from temporal_app import activities, workflows
from temporal_app import worker as worker_module
from temporal_app.activities import RenderResult
from temporal_app.workflows import (
    RENDER_TASK_QUEUE,
    REPAIR_TASK_QUEUE,
    TASK_QUEUE,
    PaperPipelineWorkflow,
)


class _Recorder:
    def __init__(self):
        self.calls: list[tuple[str, str | None]] = []

    async def execute_activity(self, fn, arg, *, task_queue=None, **_kw):
        self.calls.append((fn.__name__, task_queue))
        if fn is activities.repair_visualization_code:
            return "fixed code"
        return RenderResult(viz_id=arg.viz_id, succeeded=True)


@pytest.fixture
def recorder(monkeypatch):
    rec = _Recorder()
    monkeypatch.setattr(workflows.workflow, "execute_activity", rec.execute_activity)
    return rec


def _flagged():
    return RenderResult(viz_id="viz_1", succeeded=True, repair_recommended=True, severity="major")


async def test_new_workflows_send_repairs_to_the_repair_queue(recorder, monkeypatch):
    monkeypatch.setattr(workflows.workflow, "patched", lambda _id: True)
    ok = await PaperPipelineWorkflow()._repair_one("job_1", _flagged(), "code")
    assert ok
    assert recorder.calls == [
        ("repair_visualization_code", REPAIR_TASK_QUEUE),  # was None = the pipeline queue
        ("render_visualization", RENDER_TASK_QUEUE),
    ]


async def test_workflows_started_before_the_change_replay_on_the_old_queue(recorder, monkeypatch):
    # workflow.patched() is False when replaying history recorded before the
    # patch; the command must match that history or replay fails.
    monkeypatch.setattr(workflows.workflow, "patched", lambda _id: False)
    await PaperPipelineWorkflow()._repair_one("job_1", _flagged(), "code")
    assert recorder.calls[0] == ("repair_visualization_code", TASK_QUEUE)


def test_queues_are_distinct():
    assert len({TASK_QUEUE, RENDER_TASK_QUEUE, REPAIR_TASK_QUEUE}) == 3
    assert REPAIR_TASK_QUEUE == "paper-repair"


class _FakeWorker:
    built: list[dict] = []

    def __init__(self, client, *, task_queue, activities=(), workflows=(), max_concurrent_activities, **_kw):
        _FakeWorker.built.append({
            "queue": task_queue,
            "activities": {fn.__name__ for fn in activities},
            "workflows": list(workflows),
            "slots": max_concurrent_activities,
        })

    async def run(self):
        return None

    async def shutdown(self):
        return None


@pytest.fixture
def built_workers(monkeypatch):
    _FakeWorker.built = []

    class _Client:
        @staticmethod
        async def connect(*_a, **_k):
            return object()

    monkeypatch.setattr(worker_module, "Client", _Client)
    monkeypatch.setattr(worker_module, "Worker", _FakeWorker)
    monkeypatch.setattr(worker_module, "install_shutdown_handlers", lambda *a, **k: None)
    monkeypatch.delenv("PIPELINE_CONCURRENCY", raising=False)
    monkeypatch.delenv("REPAIR_CONCURRENCY", raising=False)
    monkeypatch.delenv("RENDER_CONCURRENCY", raising=False)
    return _FakeWorker.built


def _by_queue(built):
    return {w["queue"]: w for w in built}


async def test_worker_polls_all_three_queues_with_the_new_defaults(built_workers):
    await worker_module.main()
    by_queue = _by_queue(built_workers)
    assert set(by_queue) == {TASK_QUEUE, RENDER_TASK_QUEUE, REPAIR_TASK_QUEUE}
    assert by_queue[TASK_QUEUE]["slots"] == 4  # was 2
    assert by_queue[RENDER_TASK_QUEUE]["slots"] == 3  # unchanged
    assert by_queue[REPAIR_TASK_QUEUE]["slots"] == 3
    assert by_queue[REPAIR_TASK_QUEUE]["activities"] == {"repair_visualization_code"}
    assert by_queue[RENDER_TASK_QUEUE]["activities"] == {"render_visualization"}
    assert by_queue[TASK_QUEUE]["workflows"] == [PaperPipelineWorkflow]


async def test_slot_counts_follow_env(built_workers, monkeypatch):
    monkeypatch.setenv("PIPELINE_CONCURRENCY", "6")
    monkeypatch.setenv("REPAIR_CONCURRENCY", "2")
    await worker_module.main()
    by_queue = _by_queue(built_workers)
    assert by_queue[TASK_QUEUE]["slots"] == 6
    assert by_queue[REPAIR_TASK_QUEUE]["slots"] == 2


async def test_bad_env_falls_back_instead_of_crashing_the_worker(built_workers, monkeypatch):
    monkeypatch.setenv("PIPELINE_CONCURRENCY", "lots")
    await worker_module.main()
    assert _by_queue(built_workers)[TASK_QUEUE]["slots"] == 4


async def test_ingest_is_not_stuck_behind_a_repair_pass():
    """Slot model of the production incident: one paper's 4 repairs are
    running, then a new paper's ingest asks for a pipeline slot. Each worker
    queue is a semaphore with its slot count. No clocks: the repairs hold
    their slots until released, so the only question is whether ingest gets
    a slot while they are still running."""

    async def ingest_runs_during_repairs(pipeline_slots: int, repairs_on_pipeline: bool) -> bool:
        pipeline = asyncio.Semaphore(pipeline_slots)
        repair = asyncio.Semaphore(3)
        release = asyncio.Event()
        ingest_started = asyncio.Event()

        async def repair_activity():
            async with pipeline if repairs_on_pipeline else repair:
                await release.wait()

        async def ingest():
            async with pipeline:
                ingest_started.set()

        repairs = [asyncio.create_task(repair_activity()) for _ in range(4)]
        await asyncio.sleep(0)  # repairs take their slots
        ingest_task = asyncio.create_task(ingest())
        for _ in range(5):
            await asyncio.sleep(0)  # give ingest every chance to run
        ran = ingest_started.is_set()
        release.set()
        await asyncio.gather(*repairs, ingest_task)
        assert ingest_started.is_set()  # it does run once repairs finish
        return ran

    # Before: 2 pipeline slots, repairs on the pipeline queue -> ingest waits
    # for them (two rounds of up-to-18-minute repairs in production).
    assert await ingest_runs_during_repairs(2, repairs_on_pipeline=True) is False
    # After: repairs on their own queue -> ingest starts right away.
    assert await ingest_runs_during_repairs(4, repairs_on_pipeline=False) is True
