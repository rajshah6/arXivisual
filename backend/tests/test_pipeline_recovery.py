"""Progress and late failure messages cannot undo playable work."""

import logging
from datetime import timedelta
from unittest.mock import Mock

import pytest
import pytest_asyncio
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
from temporalio.exceptions import ActivityError

from db import connection
from db.models import Base, ProcessingJob, Visualization
from temporal_app import activities as acts
from temporal_app import workflows as flows


@pytest_asyncio.fixture
async def sessions(monkeypatch):
    engine = create_async_engine("sqlite+aiosqlite:///:memory:")
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    maker = async_sessionmaker(engine, expire_on_commit=False)
    monkeypatch.setattr(connection, "async_session_maker", maker)
    async with maker() as db:
        db.add(ProcessingJob(id="job", paper_id="paper", status="processing", sections_total=2))
        await db.commit()
    yield maker
    await engine.dispose()


@pytest.mark.parametrize("current", [True, False])
async def test_saved_clips_belong_to_this_run_only(sessions, current):
    async with sessions() as db:
        job = await db.get(ProcessingJob, "job")
        db.add(Visualization(id="clip", concept="sample", section_id="section", paper_id="paper", status="complete",
                             video_url="https://example.org/a.mp4",
                             created_at=job.created_at + timedelta(seconds=1 if current else -1)))
        await db.commit()
    await acts.record_render_failure(acts.RenderInput("job", "clip", ""))
    await acts.mark_job_failed(acts.FailInput("job", "paper", "Activity timeout"))
    await acts.update_render_progress(acts.ProgressUpdate("job", 1, 2))
    async with sessions() as db:
        job = await db.get(ProcessingJob, "job")
        assert (await db.get(Visualization, "clip")).status == "complete"
        if current:
            assert job.status == "completed" and job.progress == 1 and job.error is None
        else:
            assert job.status == "failed" and "timeout" in job.error


async def test_late_progress_never_moves_backwards(sessions):
    await acts.update_render_progress(acts.ProgressUpdate("job", 2, 2))
    await acts.update_render_progress(acts.ProgressUpdate("job", 1, 2))
    async with sessions() as db:
        assert (await db.get(ProcessingJob, "job")).sections_completed == 2


async def test_progress_timeout_does_not_cancel_remaining_renders(monkeypatch):
    final = Mock()

    async def execute(fn, arg, **settings):
        if fn is acts.ingest_paper:
            assert settings["heartbeat_timeout"] == timedelta(minutes=2)
        elif fn is acts.generate_visualizations_for_paper:
            return [acts.RenderInput("job", str(i), "") for i in range(2)]
        elif fn is acts.render_visualization:
            return acts.RenderResult(arg.viz_id, True)
        elif fn is acts.update_render_progress:
            raise ActivityError("timeout", scheduled_event_id=1, started_event_id=2, identity="",
                                activity_type="update_render_progress", activity_id="1", retry_state=None)
        elif fn is acts.finalize_job:
            assert settings["retry_policy"].maximum_attempts == 5
            final(arg)
        else:
            pytest.fail(f"unexpected activity {fn}")

    monkeypatch.setattr(flows.workflow, "execute_activity", execute)
    monkeypatch.setattr(flows.workflow, "patched", lambda _: True)
    monkeypatch.setattr(flows.workflow, "logger", logging.getLogger("workflow-test"))
    result = await flows.PaperPipelineWorkflow().run(acts.PipelineInput("job", "paper"))
    assert "rendered 2/2" in result
    final.assert_called_once_with(acts.ProgressUpdate("job", 2, 2))
