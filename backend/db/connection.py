"""
Database connection management for ArXiviz.

Uses SQLite with aiosqlite for local development.
Automatically switches to PostgreSQL when DATABASE_URL environment variable is set (Railway/Render).
"""

import logging
import os

from sqlalchemy import inspect, text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from .models import Base

# Use DATABASE_URL from environment (Railway/Render) or fallback to SQLite
DATABASE_URL = os.getenv("DATABASE_URL")

# Railway/Render provide postgres:// URLs, but we need postgresql+asyncpg://
if DATABASE_URL and DATABASE_URL.startswith("postgres://"):
    DATABASE_URL = DATABASE_URL.replace("postgres://", "postgresql+asyncpg://", 1)
elif DATABASE_URL and DATABASE_URL.startswith("postgresql://"):
    DATABASE_URL = DATABASE_URL.replace("postgresql://", "postgresql+asyncpg://", 1)
else:
    # Local development fallback
    DATABASE_URL = "sqlite+aiosqlite:///./arxiviz.db"

def _pool_env(name: str, default: int) -> int:
    try:
        return max(0, int(os.getenv(name, str(default))))
    except ValueError:
        logging.getLogger(__name__).warning("Invalid %s; using %d", name, default)
        return default


# Per-process connection ceiling = DB_POOL_SIZE + DB_MAX_OVERFLOW. Every API
# and worker replica opens its own pool against one Postgres with
# max_connections = 100 (infra/database.tf), so the worker, which scales out,
# sets a smaller pool than the defaults below (infra/container_apps.tf).
DB_POOL_SIZE = max(1, _pool_env("DB_POOL_SIZE", 5))
DB_MAX_OVERFLOW = _pool_env("DB_MAX_OVERFLOW", 10)

# Create async engine
engine = create_async_engine(
    DATABASE_URL,
    echo=os.getenv("ENVIRONMENT", "development") == "development",  # Log SQL in dev
    # Additional pool settings for PostgreSQL (ignored for SQLite)
    pool_pre_ping=True,
    pool_size=DB_POOL_SIZE,
    max_overflow=DB_MAX_OVERFLOW,
)

# Session factory
async_session_maker = async_sessionmaker(
    engine,
    class_=AsyncSession,
    expire_on_commit=False,
)


async def get_db():
    """
    FastAPI dependency that provides a database session.

    Usage in routes:
        @router.get("/example")
        async def example(db: AsyncSession = Depends(get_db)):
            ...
    """
    async with async_session_maker() as session:
        try:
            yield session
        finally:
            await session.close()


# Columns added after their table already existed in production. There is no
# alembic and create_all never alters an existing table, so each one is added
# here, idempotently. (table, column, SQL type)
_ADDED_COLUMNS = [
    ("processing_jobs", "arxiv_id", "VARCHAR"),
]
# Arbitrary constant shared by every process that migrates this database.
_MIGRATION_LOCK_KEY = 7_204_311_906

_ADDED_INDEXES = [
    ("ix_processing_jobs_arxiv_id", "processing_jobs", "arxiv_id"),
]


# How long a migration DDL statement may wait for its table lock. While an
# ALTER TABLE waits, every other query on that table queues behind it (Postgres
# lock queue), so an unbounded wait behind one slow transaction would stall
# /api/status and the worker. On timeout the statement fails: a new API
# revision fails its start-up (the old one keeps serving) and the worker
# retries (temporal_app/worker.py ensure_schema).
MIGRATION_LOCK_TIMEOUT = "5s"


async def migrate_schema(eng=None) -> None:
    """Create missing tables, then add columns and indexes that create_all
    cannot add to an existing table. Safe to run on every start of the API
    AND the worker (either may start first after a deploy, and the worker's
    ORM queries select every mapped column), and safe to run concurrently:
    on Postgres a transaction-scoped advisory lock makes API replicas and the
    worker take turns (concurrent create_all or CREATE INDEX IF NOT EXISTS
    can still collide on the catalog); SQLite is single-process locally.

    DDL is issued only for what is actually missing: ALTER TABLE ... ADD
    COLUMN IF NOT EXISTS still takes an ACCESS EXCLUSIVE lock when the column
    exists, which would briefly block the table on every restart."""
    eng = eng or engine
    async with eng.begin() as conn:
        postgres = conn.dialect.name == "postgresql"
        if postgres:
            # Wait for the other migrators without a timeout (each of them is
            # bounded by the lock_timeout below), then bound our own DDL.
            await conn.execute(text("SELECT pg_advisory_xact_lock(:k)"), {"k": _MIGRATION_LOCK_KEY})
            await conn.execute(text(f"SET LOCAL lock_timeout = '{MIGRATION_LOCK_TIMEOUT}'"))
        await conn.run_sync(Base.metadata.create_all)

        def _existing(sync_conn):
            insp = inspect(sync_conn)
            tables = {t for t, _, _ in _ADDED_COLUMNS} | {t for _, t, _ in _ADDED_INDEXES}
            return (
                {t: {c["name"] for c in insp.get_columns(t)} for t in tables},
                {t: {i["name"] for i in insp.get_indexes(t)} for t in tables},
            )

        columns, indexes = await conn.run_sync(_existing)
        for table, column, sql_type in _ADDED_COLUMNS:
            if column not in columns[table]:
                if_missing = "IF NOT EXISTS " if postgres else ""
                await conn.execute(text(f"ALTER TABLE {table} ADD COLUMN {if_missing}{column} {sql_type}"))
        for name, table, column in _ADDED_INDEXES:
            if name not in indexes[table]:
                await conn.execute(text(f"CREATE INDEX IF NOT EXISTS {name} ON {table} ({column})"))


async def init_db():
    """
    Initialize database tables.

    Call this on application startup.
    """
    await migrate_schema()
    # Idempotent data hygiene, run at every API start (one cheap scan of the
    # visualizations table): hide pre-fix truncated-id video rows where a
    # full-id row exists (see queries.supersede_legacy_truncated_rows).
    from db import queries

    async with async_session_maker() as db:
        retired = await queries.supersede_legacy_truncated_rows(db)
        if retired:
            logging.getLogger(__name__).info("Superseded %d legacy truncated-id visualization row(s)", retired)
