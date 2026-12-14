"""Retrying a paper whose job is still waiting in the worker queue.

Production, 2026-12-14: a job sat at "Queued for processing" (ingest had not
run, so job.paper_id was still NULL). The reader reloaded and pressed Start
again. Dedupe looked the paper up by paper_id, found nothing, and treated the
retry as a brand-new paper: it was refused with "The service is at capacity
for new papers right now" (the global window counts the stuck job too). Under
the window it would have been worse: Temporal answered
WorkflowAlreadyStartedError, the route could not find the live job either,
and sent the reader to the row it had just failed ("Duplicate submission").

job.arxiv_id is written at creation, so both lookups now find the job.
"""

import pytest
import pytest_asyncio
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient
from sqlalchemy import func, select, text
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
from temporalio.exceptions import WorkflowAlreadyStartedError

import analytics
import api.routes as routes_module
import api.temporal_client as temporal_client
import api.throttle as throttle
from api.routes import router
from db import connection, queries
from db.connection import get_db
from db.models import Base, ProcessingJob
from temporal_app.worker import (
    ensure_schema as real_ensure_schema,  # conftest stubs the module attr
)

PAPER = "2612.11111"


@pytest_asyncio.fixture
async def db():
    engine = create_async_engine("sqlite+aiosqlite:///:memory:")
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    maker = async_sessionmaker(engine, expire_on_commit=False)
    async with maker() as session:
        yield session
    await engine.dispose()


class FakeTemporal:
    """First start succeeds; later starts for the same workflow id raise, as
    the real server does while that workflow is still running."""

    def __init__(self):
        self.running: set[str] = set()

    async def start_workflow(self, _run, _input, *, id, task_queue, **_options):
        if id in self.running:
            raise WorkflowAlreadyStartedError(id, "PaperPipelineWorkflow")
        self.running.add(id)


@pytest_asyncio.fixture
async def client(db, monkeypatch):
    app = FastAPI()
    app.include_router(router)
    app.dependency_overrides[get_db] = lambda: db

    async def _never(*_a, **_k):
        raise AssertionError("in-process pipeline must not run with Temporal on")

    monkeypatch.setattr(routes_module, "process_paper_job", _never)
    monkeypatch.setattr(analytics, "capture", lambda *a, **k: None)
    monkeypatch.setenv("USE_TEMPORAL", "1")
    monkeypatch.delenv("TURNSTILE_SECRET_KEY", raising=False)
    monkeypatch.setenv("DAILY_NEW_PAPER_CAP", "100")
    monkeypatch.setenv("RATE_LIMIT_PROCESS_GLOBAL", "6")  # the production value
    for lim in (throttle.per_ip_limiter, throttle.per_ip_daily_limiter):
        lim.reset()
    monkeypatch.setattr(throttle.per_ip_limiter, "max_events", 100)
    monkeypatch.setattr(throttle.per_ip_daily_limiter, "max_events", 100)
    throttle.recent_jobs.clear(PAPER)
    monkeypatch.setattr(temporal_client, "_client", FakeTemporal())
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as c:
        yield c
    throttle.recent_jobs.clear(PAPER)


def _submit(client, arxiv_id=PAPER):
    return client.post("/api/process", json={"arxiv_id": arxiv_id})


async def _job_rows(db) -> int:
    return (await db.execute(select(func.count()).select_from(ProcessingJob))).scalar_one()


def _forget_in_memory_dedupe():
    # What a refresh after 10 minutes, or a request landing on the other API
    # replica, looks like: the per-process recent-jobs map has no entry.
    throttle.recent_jobs.clear(PAPER)


async def test_retry_of_queued_job_rejoins_it_even_with_the_window_full(client, db):
    # Five other papers this hour, then the reader's own: the window (6) is now full.
    for i in range(5):
        await queries.create_job(db, f"2612.0000{i}")
    first = await _submit(client)
    assert first.status_code == 200
    first_id = first.json()["job_id"]
    assert (await queries.get_job(db, first_id)).paper_id is None  # ingest has not run

    _forget_in_memory_dedupe()
    retry = await _submit(client)

    # Before the fix: 429 "The service is at capacity for new papers right now."
    assert retry.status_code == 200, retry.json()
    assert retry.json()["job_id"] == first_id
    assert retry.json()["status"] == "queued"
    assert await _job_rows(db) == 6  # no new row, nothing charged


async def test_duplicate_start_points_at_the_live_job_not_the_failed_row(client, db, monkeypatch):
    first = await _submit(client)
    first_id = first.json()["job_id"]

    # Force the race the cheap dedupe cannot see: a second row gets created
    # and its workflow start loses at the orchestrator.
    _forget_in_memory_dedupe()
    real_lookup = queries.get_active_job_for_paper
    calls = {"n": 0}

    async def _miss_once(db_, arxiv_id, **kw):
        calls["n"] += 1
        if calls["n"] == 1:
            return None  # the route's pre-admission dedupe check misses
        return await real_lookup(db_, arxiv_id, **kw)

    monkeypatch.setattr(queries, "get_active_job_for_paper", _miss_once)
    retry = await _submit(client)

    body = retry.json()
    # Before the fix: the caller got the just-failed duplicate row and its
    # poll showed "Duplicate submission; another run was already in flight."
    assert body["job_id"] == first_id
    polled = (await client.get(f"/api/status/{body['job_id']}")).json()
    assert polled["status"] == "queued"
    assert polled["error"] is None


async def test_status_reports_the_paper_before_ingest_links_it(client):
    job_id = (await _submit(client)).json()["job_id"]
    status = (await client.get(f"/api/status/{job_id}")).json()
    assert status["arxiv_id"] == PAPER  # was "unknown" until ingest ran


async def test_finished_jobs_do_not_block_a_new_run(client, db):
    first_id = (await _submit(client)).json()["job_id"]
    await queries.update_job_status(db, first_id, status="failed", error="boom")
    temporal_client._client.running.clear()  # the workflow ended
    _forget_in_memory_dedupe()
    retry = await _submit(client)
    assert retry.status_code == 200
    assert retry.json()["job_id"] != first_id


async def test_migration_adds_the_column_to_an_existing_table(tmp_path):
    # The production table predates the column; create_all never alters it.
    engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path / 'old.db'}")
    async with engine.begin() as conn:
        await conn.execute(text(
            "CREATE TABLE processing_jobs (id VARCHAR PRIMARY KEY, paper_id VARCHAR, "
            "status VARCHAR, progress FLOAT, sections_completed INTEGER, "
            "sections_total INTEGER, current_step VARCHAR, error TEXT, "
            "created_at DATETIME, completed_at DATETIME)"
        ))
        await conn.execute(text("INSERT INTO processing_jobs (id, status) VALUES ('job_old', 'completed')"))

    await connection.migrate_schema(engine)
    await connection.migrate_schema(engine)  # idempotent: second start of API or worker

    async with engine.connect() as conn:
        cols = {r[1] for r in (await conn.execute(text("PRAGMA table_info(processing_jobs)"))).all()}
        idx = {r[1] for r in (await conn.execute(text("PRAGMA index_list(processing_jobs)"))).all()}
        old = (await conn.execute(text("SELECT arxiv_id FROM processing_jobs WHERE id='job_old'"))).scalar_one()
    assert "arxiv_id" in cols
    assert "ix_processing_jobs_arxiv_id" in idx
    assert old is None  # existing rows untouched

    maker = async_sessionmaker(engine, expire_on_commit=False)
    async with maker() as session:
        job_id = await queries.create_job(session, PAPER)
        found = await queries.get_active_job_for_paper(session, PAPER)
        assert found is not None and found.id == job_id
    await engine.dispose()


async def test_worker_retries_the_migration_before_polling(monkeypatch):
    from temporal_app import worker as worker_module

    calls = {"n": 0}

    async def _flaky():
        calls["n"] += 1
        if calls["n"] < 3:
            raise ConnectionError("db not ready")

    monkeypatch.setattr(connection, "migrate_schema", _flaky)
    monkeypatch.setattr(worker_module, "SCHEMA_RETRY_DELAY_S", 0)
    await real_ensure_schema()
    assert calls["n"] == 3


async def test_worker_refuses_to_start_without_the_schema(monkeypatch):
    from temporal_app import worker as worker_module

    async def _down():
        raise ConnectionError("db down")

    built = []

    class _Worker:
        def __init__(self, *a, **k):
            built.append(k)

    monkeypatch.setattr(connection, "migrate_schema", _down)
    monkeypatch.setattr(worker_module, "SCHEMA_RETRY_DELAY_S", 0)
    monkeypatch.setattr(worker_module, "Worker", _Worker)
    monkeypatch.setattr(worker_module, "ensure_schema", real_ensure_schema)
    with pytest.raises(ConnectionError):
        await worker_module.main()
    assert built == []  # never started polling
