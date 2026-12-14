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

# Create async engine
engine = create_async_engine(
    DATABASE_URL,
    echo=os.getenv("ENVIRONMENT", "development") == "development",  # Log SQL in dev
    # Additional pool settings for PostgreSQL (ignored for SQLite)
    pool_pre_ping=True,
    pool_size=5,
    max_overflow=10,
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


async def migrate_schema(eng=None) -> None:
    """Create missing tables, then add columns and indexes that create_all
    cannot add to an existing table. Safe to run on every start of the API
    AND the worker (either may start first after a deploy, and the worker's
    ORM queries select every mapped column), and safe to run concurrently:
    on Postgres a transaction-scoped advisory lock makes API replicas and the
    worker take turns (concurrent create_all or CREATE INDEX IF NOT EXISTS
    can still collide on the catalog); SQLite is single-process locally."""
    eng = eng or engine
    async with eng.begin() as conn:
        if conn.dialect.name == "postgresql":
            await conn.execute(text("SELECT pg_advisory_xact_lock(:k)"), {"k": _MIGRATION_LOCK_KEY})
        await conn.run_sync(Base.metadata.create_all)
        if conn.dialect.name == "postgresql":
            for table, column, sql_type in _ADDED_COLUMNS:
                await conn.execute(text(f"ALTER TABLE {table} ADD COLUMN IF NOT EXISTS {column} {sql_type}"))
        else:
            for table, column, sql_type in _ADDED_COLUMNS:
                existing = await conn.run_sync(
                    lambda sync_conn, t=table: {c["name"] for c in inspect(sync_conn).get_columns(t)}
                )
                if column not in existing:
                    await conn.execute(text(f"ALTER TABLE {table} ADD COLUMN {column} {sql_type}"))
        for name, table, column in _ADDED_INDEXES:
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
