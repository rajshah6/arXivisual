"""The production admission limits, read from infra/container_apps.tf.

2026-12-14: with RATE_LIMIT_PROCESS_GLOBAL=6 a reader was refused with "The
service is at capacity for new papers right now" in an hour that already had
6 new papers (their own stuck one among them). The live app was raised to 18
per hour and 200 per day by hand; Terraform now records those values. These
tests run the real admission route with the values the file sets, so a
change to the file is a change to what these tests check.
"""

import re
from datetime import timedelta
from pathlib import Path

import pytest_asyncio
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

import api.routes as routes_module
import api.throttle as throttle
from api.routes import router
from db.connection import get_db
from db.models import Base, ProcessingJob
from db.queries import _utcnow_naive

TF = Path(__file__).resolve().parents[2] / "infra" / "container_apps.tf"


def _tf_env(name: str) -> int:
    m = re.search(rf'name\s*=\s*"{name}"\s*\n\s*value\s*=\s*"(\d+)"', TF.read_text())
    assert m, f"{name} not set in {TF}"
    return int(m.group(1))


HOURLY = _tf_env("RATE_LIMIT_PROCESS_GLOBAL")
DAILY = _tf_env("DAILY_NEW_PAPER_CAP")


def test_terraform_records_the_live_values():
    assert HOURLY == 18
    assert DAILY == 200
    # 18 an hour can reach 200 only over ~11 busy hours: the daily cap,
    # not the hourly window, stays the spend ceiling.
    assert HOURLY * 24 > DAILY


@pytest_asyncio.fixture
async def db():
    engine = create_async_engine("sqlite+aiosqlite:///:memory:")
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    maker = async_sessionmaker(engine, expire_on_commit=False)
    async with maker() as session:
        yield session
    await engine.dispose()


@pytest_asyncio.fixture
async def client(db, monkeypatch):
    app = FastAPI()
    app.include_router(router)
    app.dependency_overrides[get_db] = lambda: db

    async def _noop(*_a, **_k):
        return None

    monkeypatch.setattr(routes_module, "process_paper_job", _noop)
    monkeypatch.delenv("USE_TEMPORAL", raising=False)
    monkeypatch.delenv("TURNSTILE_SECRET_KEY", raising=False)
    monkeypatch.setenv("RATE_LIMIT_PROCESS_GLOBAL", str(HOURLY))
    monkeypatch.setenv("DAILY_NEW_PAPER_CAP", str(DAILY))
    for lim in (throttle.per_ip_limiter, throttle.per_ip_daily_limiter):
        lim.reset()
        monkeypatch.setattr(lim, "max_events", 10_000)
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as c:
        yield c


async def _others(db, n: int, minutes_ago: float, tag: str):
    """Jobs other readers started, n of them, minutes_ago in the past."""
    at = _utcnow_naive() - timedelta(minutes=minutes_ago)
    db.add_all(
        ProcessingJob(id=f"job_{tag}_{i}", status="processing", created_at=at) for i in range(n)
    )
    await db.commit()


def _submit(client, arxiv_id):
    return client.post("/api/process", json={"arxiv_id": arxiv_id})


async def test_the_reported_hour_is_now_admitted(client, db, monkeypatch):
    await _others(db, 6, minutes_ago=20, tag="busy")
    monkeypatch.setenv("RATE_LIMIT_PROCESS_GLOBAL", "6")  # the old production value
    refused = await _submit(client, "2612.11111")
    assert refused.status_code == 429
    assert "at capacity" in refused.json()["detail"]

    monkeypatch.setenv("RATE_LIMIT_PROCESS_GLOBAL", str(HOURLY))
    assert (await _submit(client, "2612.11111")).status_code == 200


async def test_hourly_window_admits_18_then_refuses(client, db):
    await _others(db, HOURLY - 1, minutes_ago=30, tag="hour")
    assert (await _submit(client, "2612.00001")).status_code == 200  # the 18th
    over = await _submit(client, "2612.00002")  # the 19th
    assert over.status_code == 429
    assert "at capacity" in over.json()["detail"]


async def test_hourly_window_rolls(client, db):
    await _others(db, HOURLY, minutes_ago=61, tag="old")  # just outside the hour
    assert (await _submit(client, "2612.00003")).status_code == 200


async def test_daily_cap_admits_200_then_refuses(client, db, monkeypatch):
    # Clock pinned to 15:00 UTC; the other papers are spread over 00:00-12:00
    # so the hourly window is not what binds.
    from datetime import datetime

    import db.queries as queries_module

    now = datetime(2026, 12, 14, 15, 0)  # naive UTC, the DB convention
    monkeypatch.setattr(routes_module, "_utcnow_naive", lambda: now)
    monkeypatch.setattr(queries_module, "_utcnow_naive", lambda: now)
    day = now.replace(hour=0)
    db.add_all(
        ProcessingJob(
            id=f"job_day_{i}", status="completed",
            created_at=day + timedelta(minutes=i * 720 / DAILY),
        )
        for i in range(DAILY - 1)
    )
    await db.commit()

    assert (await _submit(client, "2612.00004")).status_code == 200  # the 200th
    over = await _submit(client, "2612.00005")
    assert over.status_code == 429
    assert "Daily capacity" in over.json()["detail"]
