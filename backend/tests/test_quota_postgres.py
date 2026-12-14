"""The per-account quota and first sign-in against a real Postgres.

Skipped unless ARXIVISUAL_TEST_PG_URL points at a throwaway database (same
switch as test_migration_postgres.py; it DROPs the public schema there). CI
has no Postgres. These cover what SQLite cannot: SELECT ... FOR UPDATE is a
no-op there, so the "parallel submissions cannot overshoot" guarantee in
queries.create_job_within_quota is only real on Postgres, and so is the
unique-constraint race between two first sign-ins.
"""

import asyncio
import os
from datetime import timedelta

import pytest
import pytest_asyncio
from sqlalchemy import func, select, text
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from db import connection, queries
from db.models import JobOwner, ProcessingJob, User

PG_URL = os.getenv("ARXIVISUAL_TEST_PG_URL")
pytestmark = pytest.mark.skipif(not PG_URL, reason="set ARXIVISUAL_TEST_PG_URL to a scratch Postgres")

# processing_jobs as production has it today (after #138's arxiv_id column):
# the sign-in tables must appear next to an existing table, not a fresh schema.
TODAYS_TABLE = (
    "CREATE TABLE processing_jobs (id VARCHAR PRIMARY KEY, paper_id VARCHAR, arxiv_id VARCHAR, "
    "status VARCHAR, progress FLOAT, sections_completed INT, sections_total INT, "
    "current_step VARCHAR, error TEXT, created_at TIMESTAMP, completed_at TIMESTAMP)"
)
LIMIT = 3
BURST = 12


@pytest_asyncio.fixture
async def maker():
    eng = create_async_engine(PG_URL, pool_size=BURST + 2)
    async with eng.begin() as c:
        await c.execute(text("DROP SCHEMA public CASCADE"))
        await c.execute(text("CREATE SCHEMA public"))
        await c.execute(text(TODAYS_TABLE))
        await c.execute(text("INSERT INTO processing_jobs (id, status) VALUES ('job_old', 'completed')"))
    # The real start-up path, as the API and the worker run it.
    await connection.migrate_schema(eng)
    yield async_sessionmaker(eng, expire_on_commit=False)
    await eng.dispose()


async def _count(maker, model) -> int:
    async with maker() as db:
        return (await db.execute(select(func.count()).select_from(model))).scalar_one()


async def test_migration_adds_the_sign_in_tables_to_todays_schema(maker):
    async with maker() as db:
        tables = set((await db.execute(text(
            "SELECT table_name FROM information_schema.tables WHERE table_schema = 'public'"
        ))).scalars())
        foreign_keys = set((await db.execute(text(
            "SELECT conname FROM pg_constraint WHERE contype = 'f' AND conrelid = 'job_owners'::regclass"
        ))).scalars())
    assert {"users", "job_owners", "processing_jobs"} <= tables
    assert len(foreign_keys) == 2  # -> processing_jobs.id and -> users.id
    assert await _count(maker, ProcessingJob) == 1  # the existing row is untouched


async def test_parallel_submissions_cannot_overshoot_the_quota(maker):
    # One account, twelve submissions at the same instant, each on its own
    # connection as in production. Every one of them reads "0 of 3 used"
    # first; the row lock makes the recount-and-insert take turns.
    async with maker() as db:
        user = await queries.upsert_user(db, "google", "sub-1", "ada@example.edu")
    since = queries._utcnow_naive() - timedelta(hours=24)
    everyone_has_read = asyncio.Barrier(BURST)

    async def submit(i: int) -> str | None:
        async with maker() as db:
            # The route's early check: opens the transaction, sees no jobs.
            assert await queries.user_job_times_since(db, user.id, since) == []
            await everyone_has_read.wait()
            return await queries.create_job_within_quota(db, f"2401.{i:05d}", user.id, LIMIT, since)

    results = await asyncio.gather(*(submit(i) for i in range(BURST)))
    assert sum(r is not None for r in results) == LIMIT
    assert await _count(maker, JobOwner) == LIMIT


async def test_the_same_burst_overshoots_without_the_lock(maker):
    # The control: check-then-insert with no lock, which is what the route
    # would be without create_job_within_quota. If this ever stops
    # overshooting, the test above has stopped proving anything.
    async with maker() as db:
        user = await queries.upsert_user(db, "google", "sub-1", "ada@example.edu")
    since = queries._utcnow_naive() - timedelta(hours=24)
    everyone_has_read = asyncio.Barrier(BURST)

    async def submit(i: int) -> str | None:
        async with maker() as db:
            under = len(await queries.user_job_times_since(db, user.id, since)) < LIMIT
            await everyone_has_read.wait()
            return await queries.create_job(db, f"2401.{i:05d}", user_id=user.id) if under else None

    results = await asyncio.gather(*(submit(i) for i in range(BURST)))
    assert sum(r is not None for r in results) == BURST  # all twelve got through


async def test_two_first_sign_ins_at_once_make_one_account(maker):
    # Two tabs finishing Google sign-in together: both look, neither finds
    # the account, both insert. The unique (provider, subject) constraint
    # refuses one, which must then adopt the other's row.
    both_have_looked = asyncio.Barrier(2)
    original_commit = None

    async def sign_in() -> str:
        async with maker() as db:
            nonlocal original_commit
            original_commit = original_commit or type(db).commit
            first = True

            async def commit_after_both_looked():
                nonlocal first
                if first:
                    first = False
                    await both_have_looked.wait()
                await original_commit(db)

            db.commit = commit_after_both_looked
            return (await queries.upsert_user(db, "google", "sub-race", "grace@example.edu")).id

    a, b = await asyncio.gather(sign_in(), sign_in())
    assert a == b
    assert await _count(maker, User) == 1
