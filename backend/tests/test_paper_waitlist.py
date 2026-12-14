"""Verified submissions keep their place across caps, retries and API restarts."""

from datetime import timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest
import pytest_asyncio
from fastapi import FastAPI, HTTPException
from httpx import ASGITransport, AsyncClient
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
from temporalio.exceptions import WorkflowAlreadyStartedError

from api import routes, temporal_client, waitlist
from api.turnstile import TurnstileVerdict
from db import queries
from db.connection import get_db
from db.models import Base, PaperRequest, ProcessingJob


@pytest_asyncio.fixture
async def queue(monkeypatch):
    engine = create_async_engine("sqlite+aiosqlite:///:memory:")
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    sessions = async_sessionmaker(engine, expire_on_commit=False)
    start = AsyncMock()
    handle = Mock(fetch_history=AsyncMock())
    client = SimpleNamespace(start_workflow=start, get_workflow_handle=Mock(return_value=handle),
                             data_converter=SimpleNamespace(decode=AsyncMock()))
    monkeypatch.setattr(temporal_client, "get_temporal_client", AsyncMock(return_value=client))
    monkeypatch.setenv("USE_TEMPORAL", "1")
    monkeypatch.setenv("TURNSTILE_SECRET_KEY", "test")
    monkeypatch.setenv("PAPER_WAITLIST_ENABLED", "1")
    monkeypatch.setenv("DAILY_NEW_PAPER_CAP", "200")
    monkeypatch.setenv("RATE_LIMIT_PROCESS_GLOBAL", "18")
    yield sessions, start
    await engine.dispose()


async def test_verified_duplicate_and_fifo_at_capacity(queue, monkeypatch):
    sessions, start = queue
    app = FastAPI()
    app.include_router(routes.router)

    async def db_session():
        async with sessions() as db:
            yield db

    app.dependency_overrides[get_db] = db_session
    check = AsyncMock(return_value=TurnstileVerdict(False, "missing"))
    monkeypatch.setattr(routes, "verify_turnstile_detailed", check)
    monkeypatch.setenv("DAILY_NEW_PAPER_CAP", "1")
    async with sessions() as db:
        first = await queries.create_job(db, "1201.00001")
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        async def submit(paper):
            return await client.post("/api/process", json={"arxiv_id": paper})

        assert (await submit("1201.00002")).status_code == 403
        check.return_value = TurnstileVerdict(True, "ok")
        a = (await submit("1201.00002")).json()
        assert a["status"] == "queued"
        assert (await submit("1201.00002v2")).json()["job_id"] == a["job_id"]
        b = (await submit("1201.00003")).json()
        status = (await client.get("/api/status/" + b["job_id"])).json()
        assert "position 2" in status["current_step"]
        assert status["estimated_completion"] is None
        async with sessions() as db:
            assert not await waitlist.dispatch_one(db)
            assert await db.scalar(select(func.count()).select_from(ProcessingJob)) == 1
            job = await db.get(ProcessingJob, first)
            job.created_at -= timedelta(days=2)
            await db.commit()
        async with sessions() as db:
            assert await waitlist.dispatch_one(db)
            assert start.await_args.args[1].job_id == a["job_id"]
            assert not await waitlist.dispatch_one(db)
        assert (await client.get("/api/status/" + a["job_id"])).json()["status"] == "queued"
        assert "position 1" in (await client.get("/api/status/" + b["job_id"])).json()["current_step"]


async def test_quota_survives_new_session_and_dedupe_is_free(queue):
    sessions, _ = queue
    for i in range(3):
        async with sessions() as db:
            await waitlist.submit(db, str(i), "network1")
    async with sessions() as db:
        assert (await waitlist.submit(db, "1", "network1")).status == "queued"
        with pytest.raises(HTTPException) as exc:
            await waitlist.submit(db, "4", "network1")
        assert exc.value.status_code == 429
    async with sessions() as db:
        assert (await waitlist.submit(db, "4", "network2")).status == "queued"


async def test_hourly_window_and_concurrency_hold_tickets(queue, monkeypatch):
    sessions, start = queue
    monkeypatch.setenv("RATE_LIMIT_PROCESS_GLOBAL", "1")
    async with sessions() as db:
        await waitlist.submit(db, "a", "one")
        await waitlist.submit(db, "b", "two")
        assert await waitlist.dispatch_one(db)
        assert not await waitlist.dispatch_one(db)
        monkeypatch.setenv("RATE_LIMIT_PROCESS_GLOBAL", "18")
        monkeypatch.setattr(waitlist, "MAX_ACTIVE", 1)
        assert not await waitlist.dispatch_one(db)
        assert start.await_count == 1


async def test_lost_start_reply_reuses_the_same_reservation(queue, monkeypatch):
    sessions, start = queue
    monkeypatch.setenv("DAILY_NEW_PAPER_CAP", "1")
    async with sessions() as db:
        a = await waitlist.submit(db, "1201.00001", "one")
        start.side_effect = TimeoutError
        with pytest.raises(TimeoutError):
            await waitlist.dispatch_one(db)
    async with sessions() as db:
        assert not await waitlist.dispatch_one(db)
        ticket = await db.get(PaperRequest, a.job_id)
        ticket.claimed_at -= timedelta(minutes=2)
        await db.commit()
        client = await temporal_client.get_temporal_client()
        client.data_converter.decode.return_value = [start.await_args.args[1]]
        start.side_effect = WorkflowAlreadyStartedError("paper-1201.00001", "PaperPipelineWorkflow")
        assert await waitlist.dispatch_one(db)
        assert not await waitlist.dispatch_one(db)
        assert await db.scalar(select(func.count()).select_from(ProcessingJob)) == 1
        assert start.await_args_list[0] == start.await_args_list[1]


async def test_api_starts_and_cancels_dispatcher(queue, monkeypatch):
    import asyncio

    import main

    sessions, _ = queue
    started = asyncio.Event()

    async def run(maker):
        assert maker is sessions
        started.set()
        await asyncio.Event().wait()

    monkeypatch.setattr(main, "init_db", AsyncMock())
    monkeypatch.setattr(main, "async_session_maker", sessions)
    monkeypatch.setattr(main, "reap_interval_seconds", lambda: 0)
    monkeypatch.setattr(waitlist, "run_dispatcher", run)
    async with main.lifespan(main.app):
        await asyncio.wait_for(started.wait(), timeout=2)
    assert not any(t.get_name() == "paper-dispatcher" for t in asyncio.all_tasks())


async def test_old_waiting_tickets_count_from_their_actual_start(queue):
    sessions, _ = queue
    async with sessions() as db:
        for i in range(3):
            a = await waitlist.submit(db, str(i), "one")
            ticket = await db.get(PaperRequest, a.job_id)
            ticket.submitted_at -= timedelta(days=2)
            await db.commit()
            assert await waitlist.dispatch_one(db)
        with pytest.raises(HTTPException) as exc:
            await waitlist.submit(db, "next", "one")
        assert exc.value.status_code == 429


async def test_playable_paper_never_spends_another_slot(queue):
    from db.models import Visualization

    sessions, _ = queue
    async with sessions() as db:
        db.add(ProcessingJob(id="original", paper_id="paper", status="completed"))
        db.add(Visualization(id="clip", concept="x", paper_id="paper", section_id="s",
                             status="complete", video_url="https://example.org/a.mp4"))
        await db.commit()
        cached = await waitlist.submit(db, "paper", "one")
        assert cached.status == "completed" and cached.job_id == "original"
        assert not await waitlist.dispatch_one(db)


async def test_pre_queue_workflow_and_new_ticket_share_status_and_no_charge(queue, monkeypatch):
    sessions, start = queue
    monkeypatch.setattr(waitlist.throttle.per_ip_daily_limiter, "max_events", 1)
    async with sessions() as db:
        original = await queries.create_job(db, "1201.00001")
        ticket = await waitlist.submit(db, "1201.00001", "one")
        client = await temporal_client.get_temporal_client()
        client.data_converter.decode.return_value = [SimpleNamespace(job_id=original, arxiv_id="1201.00001")]
        start.side_effect = WorkflowAlreadyStartedError("paper-1201.00001", "PaperPipelineWorkflow")
        assert await waitlist.dispatch_one(db)
    async with sessions() as db:
        await queries.update_job_status(db, original, status="processing", progress=0.42)
        status = await routes.get_status(ticket.job_id, db)
        assert status.job_id == ticket.job_id and status.status == "processing" and status.progress == 0.42
        assert await queries.count_jobs_created_since(db, queries._utcnow_naive() - timedelta(hours=1)) == 1
        assert (await waitlist.submit(db, "1201.00001", "one")).job_id == ticket.job_id
        assert (await waitlist.submit(db, "1201.00002", "one")).status == "queued"
