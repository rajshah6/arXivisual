"""migrate_schema() against a real Postgres (production's database).

Skipped unless ARXIVISUAL_TEST_PG_URL points at a throwaway database, e.g.
  ARXIVISUAL_TEST_PG_URL=postgresql+asyncpg://postgres@localhost:5432/scratch
It DROPs and recreates processing_jobs there. CI has no Postgres, so the
SQLite path is covered in test_retry_while_queued.py and these document the
locking behaviour that only Postgres has.
"""

import asyncio
import os
import time

import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import create_async_engine

from db import connection

PG_URL = os.getenv("ARXIVISUAL_TEST_PG_URL")
pytestmark = pytest.mark.skipif(not PG_URL, reason="set ARXIVISUAL_TEST_PG_URL to a scratch Postgres")

TODAYS_TABLE = (
    "CREATE TABLE processing_jobs (id VARCHAR PRIMARY KEY, paper_id VARCHAR, status VARCHAR, "
    "progress FLOAT, sections_completed INT, sections_total INT, current_step VARCHAR, "
    "error TEXT, created_at TIMESTAMP, completed_at TIMESTAMP)"
)


async def _reset(with_column: bool):
    eng = create_async_engine(PG_URL)
    async with eng.begin() as c:
        await c.execute(text("DROP SCHEMA public CASCADE"))
        await c.execute(text("CREATE SCHEMA public"))
        await c.execute(text(TODAYS_TABLE))
        await c.execute(text("INSERT INTO processing_jobs (id, status) VALUES ('job_old', 'processing')"))
    await eng.dispose()
    if with_column:
        await connection.migrate_schema(create_async_engine(PG_URL))


async def _open_reader():
    """A connection sitting in a transaction that has read the table, like a
    slow request or a stuck session during a deploy."""
    conn = await create_async_engine(PG_URL).connect()
    await conn.begin()
    await conn.execute(text("SELECT * FROM processing_jobs"))
    return conn


async def _read_takes() -> float:
    t0 = time.monotonic()
    async with create_async_engine(PG_URL).connect() as c:
        await c.execute(text("SELECT status FROM processing_jobs WHERE id = 'job_old'"))
    return time.monotonic() - t0


async def test_adds_column_and_index_to_todays_table():
    await _reset(with_column=False)
    await connection.migrate_schema(create_async_engine(PG_URL))
    async with create_async_engine(PG_URL).connect() as c:
        cols = {r[0] for r in await c.execute(text(
            "SELECT column_name FROM information_schema.columns WHERE table_name = 'processing_jobs'"))}
        idx = {r[0] for r in await c.execute(text(
            "SELECT indexname FROM pg_indexes WHERE tablename = 'processing_jobs'"))}
    assert "arxiv_id" in cols and "ix_processing_jobs_arxiv_id" in idx


async def test_restart_after_migration_takes_no_table_lock():
    # Every API/worker start runs this. With the column present it must not
    # queue behind (and in front of) other users of the table.
    await _reset(with_column=True)
    reader = await _open_reader()
    try:
        await asyncio.wait_for(connection.migrate_schema(create_async_engine(PG_URL)), 2)
    finally:
        await reader.close()


async def test_a_blocked_migration_gives_up_instead_of_stalling_readers(monkeypatch):
    monkeypatch.setattr(connection, "MIGRATION_LOCK_TIMEOUT", "1s")
    await _reset(with_column=False)
    reader = await _open_reader()
    try:
        migrate = asyncio.create_task(connection.migrate_schema(create_async_engine(PG_URL)))
        await asyncio.sleep(0.2)
        # Readers queue behind the waiting ALTER, but only until it gives up.
        assert await _read_takes() < 3
        with pytest.raises(Exception, match=r"lock timeout|canceling statement"):
            await migrate
    finally:
        await reader.close()
    # Once the table is free, the retry (worker loop / API restart) succeeds.
    await connection.migrate_schema(create_async_engine(PG_URL))


async def test_concurrent_starts_on_an_empty_database():
    eng = create_async_engine(PG_URL)
    async with eng.begin() as c:
        await c.execute(text("DROP SCHEMA public CASCADE"))
        await c.execute(text("CREATE SCHEMA public"))
    await eng.dispose()
    await asyncio.gather(*[connection.migrate_schema(create_async_engine(PG_URL)) for _ in range(4)])
