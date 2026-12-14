"""FIFO admission for verified papers. The API never runs the paid pipeline.

Each ticket is also a durable handoff to Temporal. Commit the job and its
capacity reservation together before making the RPC. A restart can then
retry the same workflow without reserving a second slot.
"""
import asyncio
import logging
import os
import uuid
from datetime import timedelta

from fastapi import HTTPException
from sqlalchemy import and_, delete, func, or_, select, text
from temporalio.exceptions import WorkflowAlreadyStartedError

import analytics
from db import queries
from db.models import PaperJobAlias, PaperRequest, ProcessingJob, Visualization
from db.queries import _utcnow_naive

from . import temporal_client, throttle
from .schemas import JobStatus, ProcessResponse, StatusResponse

logger = logging.getLogger(__name__)
# Limit concurrent work as well as starts: at most two pipelines on
# each of three replicas. Waiting tickets do not keep renderers scaled up.
MAX_ACTIVE = 6
LEASE = timedelta(seconds=60)


def enabled():
    return (temporal_client.temporal_enabled()
            and bool(os.getenv("TURNSTILE_SECRET_KEY"))
            and os.getenv("PAPER_WAITLIST_ENABLED", "1") == "1")


async def _lock(db):
    # Both API replicas must observe the same FIFO head and spend counters.
    # Only hold this transaction lock around DB work, never an external RPC.
    if db.get_bind().dialect.name == "postgresql":
        await db.execute(text("SELECT pg_advisory_xact_lock(741862015)"))


async def submit(db, arxiv_id, fingerprint):
    await _lock(db)
    now = _utcnow_naive()
    prior = (await db.execute(
        select(PaperRequest, ProcessingJob.status)
        .outerjoin(PaperJobAlias, PaperJobAlias.job_id == PaperRequest.job_id)
        .outerjoin(ProcessingJob, ProcessingJob.id == func.coalesce(PaperJobAlias.target_id, PaperRequest.job_id))
        .where(PaperRequest.arxiv_id == arxiv_id)
        .order_by(PaperRequest.submitted_at.desc()).limit(1)
    )).first()
    if prior and prior[1] in (None, "queued", "processing", "completed"):
        return ProcessResponse(job_id=prior[0].job_id, arxiv_id=arxiv_id,
                               status=JobStatus(prior[1] or "queued"),
                               message="This paper already has a request.")
    # Reuse a playable result even after the short-lived ticket is gone.
    cached = await db.scalar(select(ProcessingJob.id).where(
        ProcessingJob.paper_id == arxiv_id,
        ProcessingJob.status == "completed",
        select(Visualization.id).where(
            Visualization.paper_id == arxiv_id, Visualization.status == "complete",
            Visualization.video_url.isnot(None), Visualization.section_id.isnot(None),
        ).exists(),
    ).order_by(ProcessingJob.created_at.desc()).limit(1))
    if cached and not await queries.paper_is_stale(db, arxiv_id):
        return ProcessResponse(job_id=cached, arxiv_id=arxiv_id, status=JobStatus.completed,
                               message="This paper is already available.")
    # A pending reservation still counts if the queue spans midnight.
    for limit in (throttle.per_ip_daily_limiter, throttle.per_ip_limiter):
        if limit.max_events <= 0:
            continue
        cutoff = now - timedelta(seconds=limit.window_seconds)
        used = await db.scalar(select(func.count()).select_from(PaperRequest).where(
            PaperRequest.fingerprint == fingerprint,
            PaperRequest.job_id.not_in(select(PaperJobAlias.job_id)),
            or_(PaperRequest.claimed_at >= cutoff, PaperRequest.claimed_at.is_(None)),
        ))
        if used >= limit.max_events:
            logger.info("Rate limit denied: verified request quota (client %s)", fingerprint)
            raise HTTPException(429, "You've used your share of new papers. Existing papers are still available.")
    ticket = PaperRequest(job_id="job_" + uuid.uuid4().hex, arxiv_id=arxiv_id,
                          fingerprint=fingerprint, submitted_at=now)
    db.add(ticket)
    await db.commit()
    logger.info("Queued verified paper %s (job %s) from client %s", arxiv_id, ticket.job_id, fingerprint)
    return ProcessResponse(job_id=ticket.job_id, arxiv_id=arxiv_id, status=JobStatus.queued,
                           message="Saved your place. Processing starts automatically.")


async def waiting_status(db, job_id):
    ticket = await db.get(PaperRequest, job_id)
    if ticket is None:
        return None
    ahead = await db.scalar(select(func.count()).select_from(PaperRequest).where(
        PaperRequest.claimed_at.is_(None),
        or_(PaperRequest.submitted_at < ticket.submitted_at,
            and_(PaperRequest.submitted_at == ticket.submitted_at, PaperRequest.job_id < job_id)),
    ))
    return StatusResponse(job_id=job_id, arxiv_id=ticket.arxiv_id, status=JobStatus.queued,
                          progress=0, created_at=ticket.submitted_at,
                          current_step=f"Queue position {ahead + 1}. Starts automatically, even if you close this tab.")


async def _claim(db):
    await _lock(db)
    now = _utcnow_naive()
    item = await db.scalar(select(PaperRequest).where(
        PaperRequest.sent_at.is_(None),
        or_(PaperRequest.claimed_at.is_(None), PaperRequest.claimed_at <= now - LEASE),
    ).order_by(PaperRequest.submitted_at, PaperRequest.job_id).limit(1))
    if item is None:
        return None
    if item.claimed_at is not None:
        job = await db.get(ProcessingJob, item.job_id)
        if job is None or job.status != "queued":
            # The worker advanced despite a lost acknowledgement.
            item.sent_at = now
            await db.commit()
            return None
    else:
        day_start = now.replace(hour=0, minute=0, second=0, microsecond=0)
        window = now - timedelta(seconds=throttle.global_window_seconds())
        if throttle.daily_cap_verdict(await queries.count_jobs_created_since(db, day_start), now)[0]:
            return None
        if throttle.global_window_verdict(await queries.count_jobs_created_since(db, window))[0]:
            return None
        active = await db.scalar(select(func.count()).select_from(ProcessingJob).where(
            ProcessingJob.status.in_(("queued", "processing")),
            ProcessingJob.created_at >= now - timedelta(hours=queries.STALE_JOB_HOURS),
        ))
        if active >= MAX_ACTIVE:
            return None
        db.add(ProcessingJob(id=item.job_id, created_at=now, status="queued",
                             current_step="Starting paper processing"))
    item.claimed_at = now
    await db.commit()
    return item


async def resolve_job(db, job):
    if job and job.error == queries.JOB_DUPLICATE_ERROR:
        alias = await db.get(PaperJobAlias, job.id)
        if alias:
            return await db.get(ProcessingJob, alias.target_id)
    return job


async def link_existing(db, item, client, run_id):
    """Distinguish a lost acknowledgement from a different request for this paper."""
    from temporal_app.activities import PipelineInput

    handle = client.get_workflow_handle(f"paper-{item.arxiv_id}", run_id=run_id)
    history = await handle.fetch_history()
    payloads = history.events[0].workflow_execution_started_event_attributes.input.payloads
    original, = await client.data_converter.decode(payloads, [PipelineInput])
    if original.arxiv_id != item.arxiv_id:
        raise ValueError("Unexpected workflow paper")
    if original.job_id == item.job_id:
        return False
    await _lock(db)
    target = await db.get(ProcessingJob, original.job_id)
    job = await db.get(ProcessingJob, item.job_id)
    if not target or not job or job.status != "queued" or job.paper_id is not None:
        raise ValueError("Cannot link duplicate job")
    db.add(PaperJobAlias(job_id=item.job_id, target_id=target.id))
    job.status = "failed"
    job.error = queries.JOB_DUPLICATE_ERROR
    item.sent_at = _utcnow_naive()
    await db.commit()
    return True


async def dispatch_one(db):
    from temporal_app.activities import PipelineInput
    from temporal_app.workflows import TASK_QUEUE, PaperPipelineWorkflow

    item = await _claim(db)
    if item is None:
        return False
    try:
        async with asyncio.timeout(25):
            client = await temporal_client.get_temporal_client()
            await client.start_workflow(
                PaperPipelineWorkflow.run, PipelineInput(job_id=item.job_id, arxiv_id=item.arxiv_id),
                id=f"paper-{item.arxiv_id}", task_queue=TASK_QUEUE,
            )
    except WorkflowAlreadyStartedError as exc:
        async with asyncio.timeout(20):
            if await link_existing(db, item, client, exc.run_id or None):
                return True
    except Exception:
        logger.warning("Temporal unavailable — retaining verified paper for retry")
        temporal_client.reset_temporal_client()
        raise
    item.sent_at = _utcnow_naive()
    await db.commit()
    logger.info("Accepted new paper %s (job %s) from client %s", item.arxiv_id, item.job_id, item.fingerprint)
    analytics.capture("paper_accepted", item.fingerprint,
                      {"arxiv_id": item.arxiv_id, "job_id": item.job_id, "path": "temporal"})
    return True


async def run_dispatcher(session_maker):
    sweep_at = 0
    while True:
        try:
            async with session_maker() as db:
                if asyncio.get_running_loop().time() >= sweep_at:
                    await db.execute(delete(PaperRequest).where(
                        PaperRequest.sent_at < _utcnow_naive() - timedelta(days=1),
                        PaperRequest.job_id.in_(select(ProcessingJob.id).where(
                            ProcessingJob.status.in_(("completed", "failed")))),
                    ))
                    await db.commit()
                    sweep_at = asyncio.get_running_loop().time() + 3600
                await dispatch_one(db)
        except Exception:
            logger.exception("Paper dispatcher failed. Pending tickets will retry.")
        await asyncio.sleep(10)
