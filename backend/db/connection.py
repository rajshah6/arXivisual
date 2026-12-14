"""
Database connection management for ArXiviz.

Uses SQLite with aiosqlite for local development.
Automatically switches to PostgreSQL when DATABASE_URL environment variable is set (Railway/Render).
"""

import logging
import os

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


async def init_db():
    """
    Initialize database tables.

    Call this on application startup.
    """
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    # Idempotent data hygiene, run at every API start (one cheap scan of the
    # visualizations table): hide pre-fix truncated-id video rows where a
    # full-id row exists (see queries.supersede_legacy_truncated_rows).
    from db import queries

    async with async_session_maker() as db:
        retired = await queries.supersede_legacy_truncated_rows(db)
        if retired:
            logging.getLogger(__name__).info("Superseded %d legacy truncated-id visualization row(s)", retired)
