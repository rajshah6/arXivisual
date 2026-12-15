"""Temporal worker entrypoint.

Runs two workers on one event loop:
- ``paper-pipeline``: the workflow plus the light activities (ingest, generate,
  progress, finalize). Generation is LLM-bound, not CPU-bound, so modest
  concurrency is fine.
- ``paper-render``: the CPU-heavy render activity only, capped at
  RENDER_CONCURRENCY (same knob as the legacy path). Temporal server queues any
  surplus renders — backpressure without shared semaphores.
- ``paper-repair``: the visual-QA repair activity only (an LLM call plus a
  video fetch), capped at REPAIR_CONCURRENCY, so a repair pass can never hold
  the pipeline slots that the next paper's ingest needs.

Deployed as its own Container App (same image as the API, different command),
which also moves rendering OFF the API container — /api/status polling no
longer competes with ffmpeg for CPU.

Run: python -m temporal_app.worker  (from /app inside the container)
Env: TEMPORAL_ADDRESS (host:port), TEMPORAL_NAMESPACE (default "default").
"""

from __future__ import annotations

import asyncio
import logging
import os
import signal
import sys
from datetime import timedelta
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent.parent))

# Application Insights (no-op without APPLICATIONINSIGHTS_CONNECTION_STRING).
# Before the activity/agent imports so Langfuse is bound to its own
# TracerProvider before any client exists (see telemetry.py).
import telemetry

telemetry.configure()

from temporalio.client import Client
from temporalio.worker import Worker

import analytics
from jobs.worker import parse_render_concurrency
from temporal_app.activities import (
    finalize_job,
    generate_visualizations_for_paper,
    ingest_paper,
    mark_job_failed,
    record_render_failure,
    render_visualization,
    repair_visualization_code,
    update_render_progress,
)
from temporal_app.workflows import (
    RENDER_TASK_QUEUE,
    REPAIR_TASK_QUEUE,
    TASK_QUEUE,
    PaperPipelineWorkflow,
)

# Module-level so a test can assert every activity the workflow references is
# registered: an activity invoked but not registered fails with NotFoundError
# at runtime, and once that sank whole jobs in the render-failure fallback.
PIPELINE_ACTIVITIES = [
    ingest_paper,
    generate_visualizations_for_paper,
    update_render_progress,
    finalize_job,
    mark_job_failed,
    # Still registered here for workflows that scheduled a repair on the
    # pipeline queue before REPAIR_TASK_QUEUE existed (workflow.patched in
    # workflows.py). New workflows never send it here. Remove only once
    # Temporal shows no running execution started before this was deployed:
    #   temporal workflow list --query \
    #     "ExecutionStatus='Running' AND StartTime < '<deploy time, RFC 3339>'"
    # (STALE_JOB_HOURS is no bound: the reaper fails DB rows, and workflows
    # are started without an execution timeout.)
    repair_visualization_code,
    record_render_failure,
]
RENDER_ACTIVITIES = [render_visualization]
REPAIR_ACTIVITIES = [repair_visualization_code]

# Pipeline activities mostly wait on the LLM (ingest, generation) or are tiny
# DB writes (progress, finalize), so 2 per 2 vCPU replica left the CPU idle
# while new papers queued. 4 with repairs moved out (REPAIR_ACTIVITIES).
DEFAULT_PIPELINE_CONCURRENCY = 4
DEFAULT_REPAIR_CONCURRENCY = 3


def _positive_int_env(name: str, default: int) -> int:
    try:
        return max(1, int(os.getenv(name, str(default))))
    except ValueError:
        logging.getLogger(__name__).warning("Invalid %s; using %d", name, default)
        return default

# How long a draining worker lets in-flight activities finish after SIGTERM
# before cancelling them. Scale-in and revision rolls send SIGTERM; with no
# handler Python (PID 1 — the Container App command is exec-form) ignored it
# and the platform SIGKILLed the replica after the default 30 s grace period,
# killing every render it held (Oct 1-19: 595 render activities timed out
# twice without a video). The Container App's termination grace period is
# 600 s (infra/container_apps.tf); this stays under it so the drain, not the
# kill, ends the process. A render takes minutes, not tens of minutes.
GRACEFUL_SHUTDOWN = timedelta(minutes=9)

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s - %(name)s - %(levelname)s - %(message)s",
)
logger = logging.getLogger(__name__)


def install_shutdown_handlers(
    loop: asyncio.AbstractEventLoop,
    workers: list[Worker],
    signals: tuple[signal.Signals, ...] = (signal.SIGTERM, signal.SIGINT),
) -> None:
    """On SIGTERM/SIGINT stop polling and drain both workers.

    ``Worker.shutdown()`` stops new polls and waits for running activities
    up to ``graceful_shutdown_timeout``; ``Worker.run()`` then returns, so
    ``main()``'s gather completes and the process exits on its own. A second
    signal is ignored — the drain is already under way.
    """
    draining = False

    def _begin(sig: signal.Signals) -> None:
        nonlocal draining
        if draining:
            logger.info("%s again while draining; still waiting", sig.name)
            return
        draining = True
        logger.info(
            "%s received: draining %d worker(s), up to %s for in-flight activities",
            sig.name, len(workers), GRACEFUL_SHUTDOWN,
        )
        for worker in workers:
            loop.create_task(worker.shutdown())

    for sig in signals:
        loop.add_signal_handler(sig, _begin, sig)


SCHEMA_RETRY_ATTEMPTS = 6
SCHEMA_RETRY_DELAY_S = 5.0


async def ensure_schema() -> None:
    """Bring the schema up to date before polling, or refuse to start.

    The worker's queries select every mapped column, so polling before a new
    column exists fails every activity that loads a job (twice, then the
    paper is lost). Whichever of API and worker starts first adds it; a
    transient DB error is retried like the Temporal connect below, and a
    persistent one exits so the platform restarts the container instead of
    the worker taking work it cannot do.
    """
    from db.connection import migrate_schema

    attempts = SCHEMA_RETRY_ATTEMPTS
    for attempt in range(1, attempts + 1):
        try:
            await migrate_schema()
            return
        except Exception as exc:
            if attempt == attempts:
                logger.error("Schema migration failed %d times; not starting the worker", attempts)
                raise
            delay = SCHEMA_RETRY_DELAY_S * attempt
            logger.warning("Schema migration attempt %d failed (%s); retrying in %.0fs", attempt, exc, delay)
            await asyncio.sleep(delay)


async def main() -> None:
    await ensure_schema()

    address = os.getenv("TEMPORAL_ADDRESS", "localhost:7233")
    namespace = os.getenv("TEMPORAL_NAMESPACE", "default")
    render_concurrency = parse_render_concurrency()

    use_tls = os.getenv("TEMPORAL_TLS", "0") == "1"
    logger.info(
        "Connecting to Temporal at %s (namespace=%s, tls=%s)", address, namespace, use_tls
    )
    # Container Apps fronts gRPC with HTTP/2 ingress behind TLS (:443);
    # raw TCP ingress proved unroutable on this environment.
    # Retry the connect: during a revision rollover the first attempt failed
    # (exit 1, container restarted by the platform 10s later). Exiting on a
    # transient gRPC error just adds a restart to every deploy.
    client = None
    for attempt in range(1, 7):
        try:
            client = await Client.connect(address, namespace=namespace, tls=use_tls)
            break
        except Exception as exc:
            if attempt == 6:
                raise
            logger.warning("Temporal connect attempt %d failed (%s); retrying in %ds", attempt, exc, 5 * attempt)
            await asyncio.sleep(5 * attempt)
    logger.info("Connected. Render concurrency: %d", render_concurrency)

    # Backpressure: observed in production that unbounded concurrent
    # generations (each fanning out 5 LLM tasks + render tests) starve each
    # other on the shared box until the activity timeout fires. Two papers
    # generating at once is the sweet spot for this host; the rest queue on the
    # Temporal server — which is exactly what it's for.
    pipeline_concurrency = _positive_int_env("PIPELINE_CONCURRENCY", DEFAULT_PIPELINE_CONCURRENCY)
    repair_concurrency = _positive_int_env("REPAIR_CONCURRENCY", DEFAULT_REPAIR_CONCURRENCY)
    pipeline_worker = Worker(
        client,
        task_queue=TASK_QUEUE,
        workflows=[PaperPipelineWorkflow],
        activities=PIPELINE_ACTIVITIES,
        max_concurrent_activities=pipeline_concurrency,
        graceful_shutdown_timeout=GRACEFUL_SHUTDOWN,
    )
    render_worker = Worker(
        client,
        task_queue=RENDER_TASK_QUEUE,
        activities=RENDER_ACTIVITIES,
        max_concurrent_activities=render_concurrency,
        graceful_shutdown_timeout=GRACEFUL_SHUTDOWN,
    )
    repair_worker = Worker(
        client,
        task_queue=REPAIR_TASK_QUEUE,
        activities=REPAIR_ACTIVITIES,
        max_concurrent_activities=repair_concurrency,
        graceful_shutdown_timeout=GRACEFUL_SHUTDOWN,
    )
    workers = [pipeline_worker, render_worker, repair_worker]
    install_shutdown_handlers(asyncio.get_running_loop(), workers)

    logger.info(
        "Workers running: %s (pipeline, max %d), %s (render, max %d), %s (repair, max %d)",
        TASK_QUEUE, pipeline_concurrency, RENDER_TASK_QUEUE, render_concurrency,
        REPAIR_TASK_QUEUE, repair_concurrency,
    )
    try:
        await asyncio.gather(*(w.run() for w in workers))
    finally:
        # Flush queued product events before the process goes away.
        analytics.shutdown()


if __name__ == "__main__":
    asyncio.run(main())
