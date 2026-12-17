"""The paper pipeline as a durable Temporal workflow.

Why each Temporal feature is here (they all map to failures this project has
actually had, not to technology enthusiasm):

- Durable execution: a worker killed mid-run (redeploys did this twice) no
  longer strands the job at "processing" forever — the workflow resumes after
  the last completed activity, and the checkpointed generation result means the
  LLM spend is never paid twice.
- Workflow ID = ``paper-{arxiv_id}``: duplicate submissions become structurally
  impossible at the orchestrator (the API's in-memory/DB dedupe remains as a
  cheap first line, but this is the guarantee).
- Per-activity retry policies: transient render failures (LaTeX/CPU
  contention) retry once automatically; generation retries only for a dead
  worker (heartbeat timeout) and resumes from per-visualization checkpoints,
  so a retry never pays for finished work twice. A single failed render is a
  failed visualization, not a failed job.
- Orchestration state (completion counters) lives in the workflow, not in
  shared mutable state between concurrent tasks — progress writes are issued
  by the workflow as render results arrive.

This module must stay sandbox-clean: no I/O, no heavy imports — activities
carry all side effects.
"""

from __future__ import annotations

import asyncio
from datetime import timedelta

from temporalio import workflow
from temporalio.common import RetryPolicy
from temporalio.exceptions import ActivityError, TimeoutType
from temporalio.exceptions import TimeoutError as TemporalTimeoutError

with workflow.unsafe.imports_passed_through():
    from temporal_app.activities import (
        FailInput,
        PipelineInput,
        ProgressUpdate,
        RenderInput,
        RenderResult,
        RepairInput,
        finalize_job,
        generate_visualizations_for_paper,
        ingest_paper,
        mark_job_failed,
        record_render_failure,
        render_visualization,
        repair_visualization_code,
        update_render_progress,
    )

TASK_QUEUE = "paper-pipeline"
RENDER_TASK_QUEUE = "paper-render"
# Repairs get their own line. On the pipeline queue a paper's repair pass
# (one LLM call of up to 18 min per flagged video, all started at once) took
# every pipeline slot, and the next paper's ingest, a minute of work, waited
# behind it: the reader saw "Queued for processing" for as long as that took.
REPAIR_TASK_QUEUE = "paper-repair"
# workflow.patched() marker: workflows that scheduled a repair on the pipeline
# queue before this change replay that way; new ones use REPAIR_TASK_QUEUE.
_REPAIR_QUEUE_PATCH = "repair-own-queue"

# Transient infra faults (network, DB hiccup) get one automatic retry.
_INFRA_RETRY = RetryPolicy(maximum_attempts=2)
# A repair (or a repair re-render) is a single paid LLM/render step whose
# failure keeps the original video — never worth a second attempt.
_NO_RETRY = RetryPolicy(maximum_attempts=1)
# Generation retries once. A heartbeat timeout (dead worker) or the 40-min
# start-to-close timeout can trigger it; in the latter case attempt 1 may
# still be running, which is why checkpoint ids are INSERTed under a freshly
# read index (no overwrite possible) and why the retry only fills the slots
# this run has not checkpointed — it never pays for finished work twice.
_GENERATION_RETRY = RetryPolicy(maximum_attempts=2)
# Renders and repairs heartbeat every 30 s (activities._heartbeating). Four
# missed beats means the worker is gone (scale-in, revision roll), and the
# task is re-dispatched in minutes instead of after its 25-min start-to-close
# timeout — twice. Oct 1-19 that cost 595 renders whose generation spend
# produced no video.
_RENDER_HEARTBEAT = timedelta(minutes=2)
# Fresh dispatches for a render whose task the server marked started but no
# worker ever ran. Oct 20 - Nov 2 that was 13-29 renders a day (~5%): the
# body never logged a line, both attempts died on the heartbeat timeout, and
# the Temporal server logged "Activity task already started" beside Postgres
# "context deadline exceeded" — the start was recorded, the delivery lost. A
# render that never started cost nothing, so sending it again is free; each
# dispatch can cost a retry round of heartbeat timeouts (~4 min), hence the cap.
_LOST_DISPATCH_REDISPATCHES = 2
_REDISPATCH_PATCH = "redispatch-never-started-renders"


def _never_started(exc: BaseException) -> bool:
    """True when an activity failed on its heartbeat timeout without ever
    heartbeating. Heartbeat details carry across retry attempts and the render
    beats on entry (activities._heartbeating), so empty details mean no attempt
    ever entered the activity body."""
    cause = exc.cause if isinstance(exc, ActivityError) else None
    return (
        isinstance(cause, TemporalTimeoutError)
        and cause.type == TimeoutType.HEARTBEAT
        and not cause.last_heartbeat_details
    )


def _failure_reason(exc: BaseException) -> str:
    """Human-readable cause for the job row: the innermost Temporal cause
    (activity error message or timeout type) rather than the wrapper."""
    parts: list[str] = []
    cur: BaseException | None = exc
    while cur is not None and len(parts) < 4:
        msg = str(cur).strip()
        if msg and msg not in parts:
            parts.append(msg)
        cur = cur.__cause__
    return " <- ".join(parts)[:500]


@workflow.defn
class PaperPipelineWorkflow:
    """ingest → generate → parallel renders → honest finalize."""

    @workflow.run
    async def run(self, params: PipelineInput) -> str:
        try:
            # 15 min: a real full-length paper (5k words) goes through two LLM
            # passes (summarize + organize), each retried once in-function,
            # with 300s client timeouts. 5 min fit only the abstract-only
            # ingests that #69 eliminated; the first real paper after it timed
            # out twice and failed with no error line in the logs.
            await workflow.execute_activity(
                ingest_paper,
                params,
                start_to_close_timeout=timedelta(minutes=15),
                retry_policy=_INFRA_RETRY,
            )

            # 40 min: measured generation is ~2-8 min alone, but under
            # multi-paper load it queues behind renders on the shared CPUs —
            # 25 min timed out in production the first night. (Queue WAIT
            # doesn't count here; start_to_close covers execution only.)
            render_inputs: list[RenderInput] = await workflow.execute_activity(
                generate_visualizations_for_paper,
                params,
                start_to_close_timeout=timedelta(minutes=40),
                heartbeat_timeout=timedelta(minutes=8),
                retry_policy=_GENERATION_RETRY,
            )

            total = len(render_inputs)
            if total == 0:
                await self._finalize(params.job_id, succeeded=0, total=0)
                return "no-visualizations"

            # Start all renders; the render worker's concurrency cap does the
            # throttling (Temporal queues the surplus — no semaphore needed).
            # Each render is wrapped so ONE failed activity (timeout, worker
            # death past its retry) becomes a failed RenderResult instead of
            # aborting the workflow — which used to fail the whole job and
            # strand every unfinished visualization at 'pending'.
            render_tasks = [self._render_one(ri) for ri in render_inputs]

            succeeded = 0
            results: list[RenderResult] = []
            for completed, task in enumerate(asyncio.as_completed(render_tasks), start=1):
                result: RenderResult = await task
                results.append(result)
                if result.succeeded:
                    succeeded += 1
                await workflow.execute_activity(
                    update_render_progress,
                    ProgressUpdate(job_id=params.job_id, completed=completed, total=total),
                    start_to_close_timeout=timedelta(minutes=1),
                    retry_policy=_INFRA_RETRY,
                )

            # Repair pass (one round per viz, activity-gated via env): the
            # judge's specific findings drive a targeted layout fix, then a
            # re-render overwrites the video in place. A failed repair keeps
            # the original video — defective beats absent.
            code_by_viz = {ri.viz_id: ri.manim_code for ri in render_inputs}
            to_repair = [r for r in results if r.repair_recommended]
            if to_repair:
                workflow.logger.info(
                    "Repairing %d/%d defective visualization(s)", len(to_repair), total
                )
                repaired_ok = await asyncio.gather(
                    *[self._repair_one(params.job_id, r, code_by_viz[r.viz_id]) for r in to_repair]
                )
                workflow.logger.info(
                    "Repair pass: %d/%d now defect-free", sum(repaired_ok), len(to_repair)
                )

            await self._finalize(params.job_id, succeeded=succeeded, total=total)
            defective = sum(1 for r in results if r.severity == "major")
            return f"rendered {succeeded}/{total} ({defective} flagged, {len(to_repair)} repaired)"
        except Exception as exc:
            # Mark the job failed so pollers see the truth — with the real
            # reason — then let Temporal record the workflow failure with full
            # history for debugging.
            await workflow.execute_activity(
                mark_job_failed,
                FailInput(job_id=params.job_id, arxiv_id=params.arxiv_id, reason=_failure_reason(exc)),
                start_to_close_timeout=timedelta(minutes=1),
                retry_policy=_INFRA_RETRY,
            )
            raise

    async def _execute_render(self, ri: RenderInput, retry_policy: RetryPolicy) -> RenderResult:
        """Run the render activity, dispatching it again (up to
        _LOST_DISPATCH_REDISPATCHES times) when the server lost the task
        before any attempt started. Every other failure propagates."""
        redispatches = 0
        while True:
            try:
                # 25 min: under multi-paper load (KEDA scaled out ten minutes
                # into a two-paper burst) two renders that were on track hit
                # the old 15-min ceiling and shipped as failed visualizations.
                return await workflow.execute_activity(
                    render_visualization,
                    ri,
                    task_queue=RENDER_TASK_QUEUE,
                    start_to_close_timeout=timedelta(minutes=25),
                    heartbeat_timeout=_RENDER_HEARTBEAT,
                    retry_policy=retry_policy,
                )
            except ActivityError as exc:
                # patched() last: histories recorded before this change replay
                # their original failure path instead of a new dispatch.
                if (
                    redispatches >= _LOST_DISPATCH_REDISPATCHES
                    or not _never_started(exc)
                    or not workflow.patched(_REDISPATCH_PATCH)
                ):
                    raise
                redispatches += 1
                workflow.logger.warning(
                    "Render task for %s was lost before it started (no heartbeat); "
                    "dispatching again (%d/%d)",
                    ri.viz_id, redispatches, _LOST_DISPATCH_REDISPATCHES,
                )

    async def _render_one(self, ri: RenderInput) -> RenderResult:
        try:
            return await self._execute_render(ri, _INFRA_RETRY)
        except Exception as exc:
            workflow.logger.warning("Render activity failed for %s: %s", ri.viz_id, exc)
            # Best effort: the recorder keeps the row from stranding at
            # 'pending', but a recorder failure must never abort the job.
            try:
                await workflow.execute_activity(
                    record_render_failure,
                    ri,
                    start_to_close_timeout=timedelta(minutes=1),
                    retry_policy=_INFRA_RETRY,
                )
            except Exception as rec_exc:
                workflow.logger.warning("Could not record render failure for %s: %s", ri.viz_id, rec_exc)
            return RenderResult(viz_id=ri.viz_id, succeeded=False)

    async def _repair_one(self, job_id: str, result: RenderResult, code: str) -> bool:
        """Repair one defective visualization; returns True if the re-render
        came back defect-free. Never raises — original video stays on failure."""
        repair_queue = REPAIR_TASK_QUEUE if workflow.patched(_REPAIR_QUEUE_PATCH) else TASK_QUEUE
        try:
            fixed_code = await workflow.execute_activity(
                repair_visualization_code,
                RepairInput(
                    job_id=job_id,
                    viz_id=result.viz_id,
                    manim_code=code,
                    issues=result.issues,
                ),
                # 18 min: vision-grounded repair (frames + 16k reasoning budget)
                # measured slower than the text path — a 10-min cap timed out a
                # repair that was on track in the first production benchmark.
                task_queue=repair_queue,
                start_to_close_timeout=timedelta(minutes=18),
                heartbeat_timeout=_RENDER_HEARTBEAT,
                retry_policy=_NO_RETRY,  # a repair is one LLM call — don't double-spend
            )
            rerender = await self._execute_render(
                RenderInput(
                    job_id=job_id,
                    viz_id=result.viz_id,
                    manim_code=fixed_code,
                    is_repair=True,
                ),
                _NO_RETRY,  # original video already exists as fallback
            )
            return rerender.succeeded and rerender.severity != "major"
        except Exception as exc:
            workflow.logger.warning("Repair failed for %s: %s", result.viz_id, exc)
            return False

    async def _finalize(self, job_id: str, succeeded: int, total: int) -> None:
        await workflow.execute_activity(
            finalize_job,
            ProgressUpdate(job_id=job_id, completed=succeeded, total=total),
            start_to_close_timeout=timedelta(minutes=1),
            retry_policy=_INFRA_RETRY,
        )
