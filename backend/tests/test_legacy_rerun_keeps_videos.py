"""Legacy (USE_TEMPORAL=0) path: a re-run gets new viz ids and only retires
the previous run's videos once it has produced its own. It used to reuse
viz_x_1..5, blanking the old videos before the new ones existed."""

from datetime import datetime, timedelta
from types import SimpleNamespace

import pytest_asyncio
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from db import queries
from db.models import Base, Paper, ProcessingJob, Section, Visualization
from jobs import worker

PID = "2610.00002"
OLD = datetime.utcnow() - timedelta(days=1)


@pytest_asyncio.fixture
async def maker(tmp_path, monkeypatch):
    engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path / 't.db'}")
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    maker = async_sessionmaker(engine, expire_on_commit=False)
    async with maker() as db:
        db.add(Paper(id=PID, title="T", authors=["A"], abstract="abs"))
        db.add(Section(id="s0", paper_id=PID, title="Intro", content="word " * 1000, order_index=0))
        db.add(Visualization(id="viz_2610_00002_1", paper_id=PID, section_id="s0", concept="old",
                             status="complete", video_url="/api/video/old", created_at=OLD))
        db.add(ProcessingJob(id="job_new", status="queued", progress=0.0, created_at=datetime.utcnow()))
        await db.commit()

    async def fake_generate(_paper):
        return [SimpleNamespace(concept="new", section_id="s0", storyboard="sb", manim_code="code")]

    monkeypatch.setattr(worker, "async_session_maker", maker)
    monkeypatch.setattr(worker, "generate_visualizations", fake_generate)
    monkeypatch.setattr(worker.asyncio, "sleep", _no_sleep)
    yield maker
    await engine.dispose()


async def _no_sleep(_seconds):
    return None


async def _rows(maker):
    async with maker() as db:
        return {r.id: r for r in await queries.get_visualizations_for_paper(db, PID, include_superseded=True)}


async def test_failed_rerun_keeps_the_previous_videos(maker, monkeypatch):
    async def failing_render(**_kw):
        raise RuntimeError("render broke")

    monkeypatch.setattr(worker, "process_visualization", failing_render)
    await worker._process_paper_job_impl("job_new", PID)

    rows = await _rows(maker)
    assert rows["viz_2610_00002_1"].status == "complete"
    assert rows["viz_2610_00002_1"].video_url == "/api/video/old"
    assert rows["viz_2610_00002_2"].status == "failed"


async def test_successful_rerun_supersedes_the_previous_videos(maker, monkeypatch):
    async def ok_render(viz_id, **_kw):
        return f"/api/video/{viz_id}"

    monkeypatch.setattr(worker, "process_visualization", ok_render)
    await worker._process_paper_job_impl("job_new", PID)

    rows = await _rows(maker)
    assert rows["viz_2610_00002_1"].status == "superseded"
    assert rows["viz_2610_00002_2"].status == "complete"
    assert rows["viz_2610_00002_2"].video_url == "/api/video/viz_2610_00002_2"
