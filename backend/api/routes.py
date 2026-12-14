"""
FastAPI routes for the ArXiviz API.

Now using SQLite database and local Manim rendering.
"""

import asyncio
import hmac
import logging
import os
import re
import uuid
from datetime import datetime, timedelta

from fastapi import APIRouter, BackgroundTasks, Depends, Header, HTTPException, Request
from fastapi.responses import FileResponse, RedirectResponse
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

import analytics
from db import queries
from db.connection import get_db
from db.queries import _utcnow_naive
from ingestion.text_normalize import normalize_display_text, tex_to_text
from jobs import process_paper_job
from rendering import extract_scene_name, get_video_path, get_video_url, process_visualization

from . import auth
from .schemas import (
    AccountResponse,
    AuthConfigResponse,
    FeedbackRequest,
    FeedbackResponse,
    GoogleSignInRequest,
    HealthResponse,
    JobStatus,
    PaperListResponse,
    PaperResponse,
    PaperSummary,
    ProcessRequest,
    ProcessResponse,
    RenderRequest,
    RenderResponse,
    SectionResponse,
    SectionVideo,
    SessionResponse,
    StatusResponse,
    StepInfo,
    VisualizationResponse,
    VisualizationStatus,
)
from .throttle import (
    USER_QUOTA_WINDOW,
    client_ip,
    daily_cap_verdict,
    enforce,
    enforce_all,
    feedback_limiter,
    global_window_seconds,
    global_window_verdict,
    ip_fingerprint,
    per_ip_daily_limiter,
    per_ip_limiter,
    per_user_daily_limit,
    recent_jobs,
    request_context,
    sign_in_limiter,
    user_daily_limit,
    user_quota_verdict,
)
from .turnstile import turnstile_cdata, verify_turnstile_detailed

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api")

# DB datetimes are naive UTC (backend convention #6); a naive floor for sorting.
_NAIVE_EPOCH = datetime(1970, 1, 1)  # noqa: DTZ001


def _first_video_url(videos: list[SectionVideo] | None) -> str | None:
    """Legacy single-video field: the newest complete video, if any."""
    return videos[0].video_url if videos else None


def _viz_order(v) -> tuple:
    """Newest first; equal timestamps break on the numeric id suffix (a
    string tiebreak ordered viz_x_9 before viz_x_10)."""
    m = re.search(r"_(\d+)$", v.id)
    return (v.created_at or _NAIVE_EPOCH, int(m.group(1)) if m else 0, v.id)


def _authorize_render(secret: str | None) -> None:
    """Guard the raw-code render endpoint.

    ``POST /api/render`` executes caller-supplied Python via Manim, so it must
    never be openly reachable in production. Outside production it stays open for
    local development; in production it is disabled entirely unless RENDER_API_SECRET
    is configured AND the caller presents it. We return 404 (not 403) so the
    endpoint's existence isn't advertised.
    """
    if os.getenv("ENVIRONMENT", "development").lower() != "production":
        return
    expected = os.getenv("RENDER_API_SECRET")
    # Timing-safe comparison; the explicit None guard keeps compare_digest from
    # being handed a non-str. No configured secret in prod = fully disabled.
    if expected and secret is not None and hmac.compare_digest(secret, expected):
        return
    raise HTTPException(status_code=404, detail="Not found")


async def _refuse_unstarted_job(
    db: AsyncSession, job_id: str, arxiv_id: str, ip: str, exc: Exception,
    *, ip_charged: bool = True,
) -> HTTPException:
    """Fail closed after the Temporal start failed: retire the job row, give
    back what admission charged, and return the 503 for the caller to raise.
    ``ip_charged=False`` when admission never recorded per-IP slots for this
    request (an unlimited account): releasing would hand back a slot some
    other request from the same address paid for.

    This used to fail OPEN — run the paper on the in-process BackgroundTasks
    path. That runs the whole pipeline (LLM calls, up to 3 Manim renders, since
    RENDER_CONCURRENCY is unset on the API) inside the single uvicorn process:
    its last episode, 36 runs on Sep 9-15 2026 (all "tcp connect error"),
    peaked at 2,206 MiB and sat at the 2 vCPU limit on one pod. That fallback
    was the only reason the API was sized 2 vCPU / 4 GiB; normal API traffic
    peaks at ~270 mcores / ~730 MiB (Azure Monitor, Sep 16 - Oct 8). With it
    gone the API fits 0.5 vCPU / 1 GiB (about CA$78/mo less), and a Temporal
    blip costs the user a retry instead of risking an OOM kill of every
    request on the replica.
    """
    from temporalio.service import RPCError

    from .temporal_client import reset_temporal_client

    # ONE line that keeps the exact phrase "Temporal unavailable": the
    # arxivisual-temporal-fallback log alert (PR #88, infra/alerts.tf) matches
    # it, and the console log splits a traceback into separate rows. A down
    # server surfaces two ways: an RPCError from start_workflow on the cached
    # client (the Sep 9-15 "tcp connect error"s), then — because that client
    # is dropped below — RuntimeError("Failed client connect: ...") from
    # Client.connect on every later request of the same outage (temporalio
    # 1.32 raises it from its Rust bridge). Both tracebacks are SDK internals;
    # anything else is a bug in the start path, where the traceback is the
    # diagnosis.
    outage = isinstance(exc, RPCError) or (
        isinstance(exc, RuntimeError) and str(exc).startswith("Failed client connect")
    )
    logger.error(
        "Temporal unavailable — refused new paper with 503, nothing ran in-process "
        "(job=%s paper=%s error=%r)",
        job_id, arxiv_id, exc,
        exc_info=not outage,
    )
    try:
        await queries.update_job_status(
            db, job_id, status="failed", error=queries.JOB_NOT_STARTED_ERROR,
        )
    except Exception:
        # The database may be what is down. The 503 still goes out; a row left
        # at "queued" is failed by reap_stale_jobs after STALE_JOB_HOURS.
        logger.exception("Could not retire unstarted job %s", job_id)
    recent_jobs.clear(arxiv_id)
    # Never keep a client that just failed: the next request connects afresh.
    reset_temporal_client()
    # Give back the per-IP slots enforce_all charged this request. The durable
    # daily cap, global window and per-account quota skip the row via
    # JOB_NOT_STARTED_ERROR.
    if ip_charged:
        per_ip_limiter.release(ip)
        per_ip_daily_limiter.release(ip)
    return HTTPException(
        status_code=503,
        detail="Processing is temporarily unavailable. Please try again in a minute.",
        headers={"Retry-After": "60"},
    )


def _wait_phrase(seconds: int) -> str:
    """'about 5 hours' / 'about 20 minutes' — the browser cannot read our
    Retry-After header (cross-origin, not CORS-exposed), so the sentence has
    to carry the wait."""
    if seconds >= 5400:
        return f"about {round(seconds / 3600)} hours"
    if seconds >= 3600:
        return "about an hour"
    minutes = max(1, round(seconds / 60))
    return f"about {minutes} minute{'s' if minutes != 1 else ''}"


def _user_quota_exceeded(limit: int, retry_after: int) -> HTTPException:
    papers = "new paper" if limit == 1 else "new papers"
    return HTTPException(
        status_code=429,
        detail=(
            f"You've started {limit} {papers} in the last 24 hours, which is the limit per "
            f"account. Your next one opens up in {_wait_phrase(retry_after)}."
        ),
        headers={"Retry-After": str(retry_after)},
    )


async def _account_response(db: AsyncSession, user) -> AccountResponse:
    limit = user_daily_limit(user)
    now = _utcnow_naive()
    started = await queries.user_job_times_since(db, user.id, now - USER_QUOTA_WINDOW)
    over, retry_after = user_quota_verdict(limit, started, now)
    return AccountResponse(
        email=user.email,
        unlimited=limit is None,
        daily_limit=limit,
        used=len(started),
        remaining=None if limit is None else max(0, limit - len(started)),
        next_available_in=retry_after if over else None,
    )


# === Endpoints ===

@router.get("/auth/config", response_model=AuthConfigResponse)
async def auth_config():
    """What the page needs to offer sign-in. The client ID is served from here
    (it is public) so the API's env is its one home: flipping REQUIRE_SIGN_IN
    or rotating the client needs no frontend rebuild."""
    configured = auth.sign_in_configured()
    return AuthConfigResponse(
        google_client_id=auth.google_client_id() if configured else None,
        sign_in_required=auth.sign_in_required(),
        # So the sign-in prompt can say how many, without a copy in the frontend.
        daily_limit=per_user_daily_limit() or None,
    )


@router.post("/auth/google", response_model=SessionResponse)
async def sign_in_with_google(
    request: GoogleSignInRequest,
    http_request: Request,
    db: AsyncSession = Depends(get_db),
):
    """Exchange a Google ID token for a session token (see api/auth.py)."""
    if not auth.sign_in_configured():
        raise HTTPException(status_code=404, detail="Not found")
    ip = client_ip(http_request)
    fingerprint = ip_fingerprint(ip)
    enforce(sign_in_limiter, ip, "Too many sign-in attempts from this address. Try again later.",
            client_tag=fingerprint)
    try:
        identity = await auth.verify_google_credential(request.credential)
    except auth.SignInUnavailable as exc:
        logger.error("Sign-in unavailable: %s", exc)
        raise HTTPException(
            status_code=503,
            detail="Sign-in is temporarily unavailable. Please try again in a minute.",
            headers={"Retry-After": "60"},
        ) from exc
    except auth.InvalidCredential as exc:
        logger.info("Google sign-in rejected: %s (client %s)", exc, fingerprint)
        raise HTTPException(
            status_code=401, detail="Google sign-in could not be verified. Please try again.",
        ) from exc

    user = await queries.upsert_user(db, auth.PROVIDER_GOOGLE, identity.subject, identity.email)
    if user.disabled:
        logger.info("Sign-in refused for disabled account %s (client %s)", user.id, fingerprint)
        raise HTTPException(status_code=403, detail="This account can't start new papers.")
    token, expires_at = auth.issue_session_token(user.id)
    logger.info("Signed in account %s (client %s)", user.id, fingerprint)
    return SessionResponse(
        token=token, expires_at=expires_at, account=await _account_response(db, user),
    )


@router.get("/me", response_model=AccountResponse)
async def get_account(http_request: Request, db: AsyncSession = Depends(get_db)):
    """The signed-in account and its remaining quota. 401 = no live session
    (never signed in, expired, or signed with a rotated secret): sign in again."""
    user = await auth.session_user(http_request, db)
    if user is None:
        raise HTTPException(
            status_code=401, detail="Not signed in.", headers={"WWW-Authenticate": "Bearer"},
        )
    if user.disabled:
        raise HTTPException(status_code=403, detail="This account can't start new papers.")
    return await _account_response(db, user)


@router.post("/process", response_model=ProcessResponse)
async def start_processing(
    request: ProcessRequest,
    http_request: Request,
    background_tasks: BackgroundTasks,
    db: AsyncSession = Depends(get_db)
):
    """
    Start processing an arXiv paper.

    Returns immediately with a job_id. Poll /api/status/{job_id} for progress.
    Duplicate submissions for a paper already in flight return the existing
    job instead of starting (and paying for) a second pipeline.
    """
    arxiv_id = request.arxiv_id

    # Opportunistic hygiene: jobs stranded at queued/processing by an
    # interrupted worker would otherwise satisfy the dedupe check forever and
    # block re-processing. Reap them before looking for an active job.
    try:
        reaped = await queries.reap_stale_jobs(db)
        if reaped:
            logger.info("Reaped %d stale job(s) before submission", reaped)
    except Exception:
        logger.exception("Stale-job reaping failed; continuing with submission")

    # Dedupe: an in-flight job for this paper is returned as-is. The in-memory
    # map covers the seconds before the worker links job.paper_id; the DB query
    # covers everything after (including submissions from other clients).
    existing_id = recent_jobs.get(arxiv_id)
    if existing_id is None:
        existing = await queries.get_active_job_for_paper(db, arxiv_id)
        existing_id = existing.id if existing else None
    if existing_id is not None:
        job = await queries.get_job(db, existing_id)
        if job and job.status in ("queued", "processing"):
            return ProcessResponse(
                job_id=existing_id,
                arxiv_id=arxiv_id,
                status=JobStatus(job.status),
                message="This paper is already being processed. Poll /api/status/{job_id} for updates.",
            )
        recent_jobs.clear(arxiv_id)

    # Admission control — every accepted job spends real LLM + render money,
    # and this endpoint is public on an open-source codebase, so each layer
    # below assumes the previous one is being gamed:
    #   1. durable daily cap (Postgres-backed: the hard spend ceiling) — checked
    #      first so a capped day doesn't burn a human's single-use Turnstile token
    #   2. the signed-in account and its daily quota (api/auth.py; the
    #      per-person limit — required once REQUIRE_SIGN_IN is set)
    #   3. proof-of-humanity (server-verified; direct API scripts never pass)
    #   4. per-IP hourly + daily sliding windows (in-memory), peeked together
    #      and recorded only once every layer passes
    ip = client_ip(http_request)
    # Fingerprint first (the log queries extract it), then request forensics.
    fingerprint = ip_fingerprint(ip)
    client_tag = f"{fingerprint} {request_context(http_request)}"

    now = _utcnow_naive()
    day_start = now.replace(hour=0, minute=0, second=0, microsecond=0)
    started_today = await queries.count_jobs_created_since(db, day_start)
    exhausted, retry_after = daily_cap_verdict(started_today, now)
    if exhausted:
        logger.warning(
            "Daily new-paper cap reached (%d) — rejecting %s from client %s",
            started_today, arxiv_id, client_tag,
        )
        raise HTTPException(
            status_code=429,
            detail=(
                "Daily capacity for new papers is used up. Already-visualized "
                "papers are still available in Explore; new ones resume tomorrow."
            ),
            headers={"Retry-After": str(retry_after)},
        )

    # Durable global window (rolling, jobs-table-counted so every replica sees
    # the same number). Before Turnstile for the same reason as the daily cap.
    window_seconds = global_window_seconds()
    started_in_window = await queries.count_jobs_created_since(db, now - timedelta(seconds=window_seconds))
    saturated, retry_after = global_window_verdict(started_in_window)
    if saturated:
        logger.info(
            "Rate limit denied: The service is at capacity for new papers right now (%d in %ds) (client %s)",
            started_in_window, window_seconds, client_tag,
        )
        raise HTTPException(
            status_code=429,
            detail="The service is at capacity for new papers right now. Try again later.",
            headers={"Retry-After": str(retry_after)},
        )

    # Who is asking. After the global ceilings (a capped day should say so,
    # not send someone through sign-in first) and before Turnstile (an account
    # over its quota keeps its single-use token). Without a session this is
    # the anonymous path, which REQUIRE_SIGN_IN closes.
    user = await auth.session_user(http_request, db)
    if user is None and auth.sign_in_required():
        raise HTTPException(
            status_code=401,
            detail="Sign in to visualize a new paper.",
            headers={"WWW-Authenticate": "Bearer"},
        )
    # Plain values from here on: the ORM row is not touched again.
    user_id: str | None = None
    user_limit: int | None = None
    ip_exempt = False
    if user is not None:
        if user.disabled:
            logger.info("Disabled account %s refused (client %s)", user.id, client_tag)
            raise HTTPException(status_code=403, detail="This account can't start new papers.")
        user_id = user.id
        user_limit = user_daily_limit(user)
        # An unlimited account is not held to an address's share either —
        # 3/day per IP would make "unlimited" mean three.
        ip_exempt = bool(user.unlimited)
        started = await queries.user_job_times_since(db, user_id, now - USER_QUOTA_WINDOW)
        over, retry_after = user_quota_verdict(user_limit, started, now)
        if over:
            logger.info(
                "Account quota reached (%d/%d) — rejecting %s for %s (client %s)",
                len(started), user_limit, arxiv_id, user_id, client_tag,
            )
            raise _user_quota_exceeded(user_limit, retry_after)

    verdict = await verify_turnstile_detailed(
        request.turnstile_token, ip, expected_cdata=turnstile_cdata(arxiv_id),
    )
    if not verdict.ok:
        logger.info("Turnstile check failed: %s (client %s)", verdict.reason, client_tag)
        raise HTTPException(
            status_code=403,
            detail="Human verification failed. Reload the page and try again.",
        )
    if verdict.token_age_s is not None:
        logger.info("Turnstile ok token_age=%.1fs (client %s)", verdict.token_age_s, client_tag)

    if not ip_exempt:
        enforce_all(
            [
                (per_ip_limiter, ip, "Rate limit reached for starting new papers. Try again later."),
                (per_ip_daily_limiter, ip,
                 "You've started today's share of new papers from this address. Try again tomorrow."),
            ],
            client_tag=client_tag,
        )

    # Create job in database. For an account with a quota the count is taken
    # again under a lock, atomically with the insert: the check above ran
    # before Turnstile, and the account's own parallel submissions may all
    # have passed it since.
    if user_id is not None and user_limit is not None:
        quota_since = now - USER_QUOTA_WINDOW
        job_id = await queries.create_job_within_quota(db, arxiv_id, user_id, user_limit, quota_since)
        if job_id is None:
            per_ip_limiter.release(ip)
            per_ip_daily_limiter.release(ip)
            started = await queries.user_job_times_since(db, user_id, quota_since)
            _, retry_after = user_quota_verdict(user_limit, started, now)
            logger.info(
                "Account quota reached at insert (%d/%d) — rejecting %s for %s (client %s)",
                len(started), user_limit, arxiv_id, user_id, client_tag,
            )
            raise _user_quota_exceeded(user_limit, max(1, retry_after))
    else:
        job_id = await queries.create_job(db, arxiv_id, user_id=user_id)
    # Remember the job this paper already maps to, if any, BEFORE overwriting
    # it: two submissions that both passed the dedupe check above (a double
    # click, two tabs) each create a row, and the one whose workflow start
    # loses needs to point its caller at the winner. The DB finds the winner
    # by job.arxiv_id; this is the fallback for rows created before that
    # column existed.
    prior_job_id = recent_jobs.get(arxiv_id)
    recent_jobs.put(arxiv_id, job_id)
    logger.info(
        "Accepted new paper %s (job %s) from client %s account=%s",
        arxiv_id, job_id, client_tag, user_id or "-",
    )

    # Durable path (USE_TEMPORAL=1): start a Temporal workflow. Execution
    # happens on the worker app and survives restarts/redeploys; the workflow
    # ID makes duplicate submissions structurally impossible at the
    # orchestrator. Fail-closed: if the start fails, the job is retired and the
    # caller gets a 503 with Retry-After — the paper never runs in this process
    # (see _refuse_unstarted_job for why). The in-process BackgroundTasks path
    # below is only for USE_TEMPORAL=0 (local dev, tests).
    started_durably = False
    from .temporal_client import temporal_enabled

    if temporal_enabled():
        try:
            from temporalio.exceptions import WorkflowAlreadyStartedError

            from temporal_app.activities import PipelineInput
            from temporal_app.workflows import TASK_QUEUE, PaperPipelineWorkflow

            from .temporal_client import get_temporal_client

            temporal = await get_temporal_client()
            try:
                await temporal.start_workflow(
                    PaperPipelineWorkflow.run,
                    PipelineInput(job_id=job_id, arxiv_id=arxiv_id),
                    id=f"paper-{arxiv_id}",
                    task_queue=TASK_QUEUE,
                )
                started_durably = True
            except WorkflowAlreadyStartedError:
                # A workflow for this paper is already running (race past the
                # cheap dedupe). Retire the row we just created and point the
                # caller at the live job: the DB's answer when ingest has
                # linked the paper, else the job this paper mapped to before
                # we overwrote it. Returning our own, just-failed row sent the
                # second tab to a "failed" page while the paper was running.
                await queries.update_job_status(
                    db, job_id, status="failed", error=queries.JOB_DUPLICATE_ERROR,
                )
                active = await queries.get_active_job_for_paper(db, arxiv_id)
                live_job_id = active.id if active else prior_job_id
                if live_job_id:
                    # Keep later duplicates deduping to the live job, not to
                    # the row we just retired.
                    recent_jobs.put(arxiv_id, live_job_id)
                else:
                    recent_jobs.clear(arxiv_id)
                return ProcessResponse(
                    job_id=live_job_id or job_id,
                    arxiv_id=arxiv_id,
                    status=JobStatus(active.status) if active else JobStatus.queued,
                    message="This paper is already being processed. Poll /api/status/{job_id} for updates.",
                )
        except Exception as exc:
            raise await _refuse_unstarted_job(
                db, job_id, arxiv_id, ip, exc, ip_charged=not ip_exempt,
            ) from exc

    if not started_durably:
        # Legacy path, USE_TEMPORAL=0 only: with Temporal on, every outcome
        # above started the workflow, returned, or raised. In-process background
        # task (does not survive restarts).
        background_tasks.add_task(process_paper_job, job_id, arxiv_id)

    # Product event (no-op without POSTHOG_API_KEY). The pseudonymous
    # fingerprint stays the distinct_id — the account's id and email never
    # leave this service; analytics only learns whether there was a session.
    # Duplicate submissions returned above never get here.
    analytics.capture(
        "paper_accepted", fingerprint,
        {
            "arxiv_id": arxiv_id, "job_id": job_id,
            "path": "temporal" if started_durably else "legacy",
            "signed_in": user_id is not None,
        },
    )

    return ProcessResponse(
        job_id=job_id,
        arxiv_id=arxiv_id,
        status=JobStatus.queued,
        message="Processing started. Poll /api/status/{job_id} for updates."
    )


@router.get("/status/{job_id}", response_model=StatusResponse)
async def get_status(job_id: str, db: AsyncSession = Depends(get_db)):
    """
    Get the processing status of a job.

    Team 4 polls this endpoint to track progress.
    """
    job = await queries.get_job(db, job_id)

    if job:
        # Build steps_completed from job progress
        progress = job.progress or 0.0
        steps = [
            StepInfo(
                name="fetch_paper",
                status="complete" if progress > 0.1 else ("in_progress" if progress > 0.0 else "pending"),
            ),
            StepInfo(
                name="parse_sections",
                status="complete" if progress > 0.25 else ("in_progress" if progress > 0.1 else "pending"),
            ),
            StepInfo(
                name="generate_visualizations",
                status="complete" if progress > 0.4 else ("in_progress" if progress > 0.25 else "pending"),
            ),
            StepInfo(
                name="render_videos",
                status="complete" if progress >= 1.0 else ("in_progress" if progress > 0.4 else "pending"),
            ),
        ]

        return StatusResponse(
            job_id=job.id,
            arxiv_id=job.paper_id or job.arxiv_id or "unknown",
            status=JobStatus(job.status),
            progress=progress,
            current_step=job.current_step,
            sections_completed=job.sections_completed or 0,
            sections_total=job.sections_total or 0,
            steps_completed=steps,
            error=job.error,
            created_at=job.created_at,
            estimated_completion=job.created_at + timedelta(minutes=5) if job.status != "completed" else None
        )

    # Job not found - return 404
    raise HTTPException(
        status_code=404,
        detail=f"Job '{job_id}' not found"
    )


@router.get("/paper/{arxiv_id:path}", response_model=PaperResponse)
async def get_paper(arxiv_id: str, db: AsyncSession = Depends(get_db)):
    """
    Get a processed paper with all sections and visualizations.

    Returns 404 if the paper hasn't been processed yet. ``:path`` so old-style
    ids with a category prefix (``math/0612817``, ``hep-th/9711200``) route —
    a plain segment param 404'd ten library papers.
    """
    # Version suffix only ("1706.03762v1" -> "1706.03762"); splitting on any
    # 'v' mangled category prefixes like adap-org/… and quant-ph/….
    base_id = re.sub(r"v\d+$", "", arxiv_id)

    paper = await queries.get_paper(db, base_id)

    if paper and await queries.paper_is_stale(db, base_id):
        # Pre-fix ingest of the abstract page, not the paper. Reported as not
        # visualized so the reader offers "Start Processing", which re-ingests.
        raise HTTPException(
            status_code=404,
            detail=f"Paper '{arxiv_id}' has no usable stored text; process it again to regenerate it.",
        )

    if paper:
        # Convert database models to response schemas
        sections = sorted(paper.sections, key=lambda s: s.order_index)

        # Previous runs' rows are kept for feedback integrity but never shown.
        visible_viz = [v for v in paper.visualizations if v.status != "superseded"]
        # Every COMPLETE video per section, newest first. The old picker kept
        # one row per section and could prefer a stale previous-run row (the
        # relationship loads in heap order); pending/failed rows with a
        # leftover video_url were also mapped.
        section_videos: dict[str, list[SectionVideo]] = {}
        ordered = sorted(visible_viz, key=_viz_order, reverse=True)
        for v in ordered:
            if v.status == "complete" and v.video_url and v.section_id:
                section_videos.setdefault(v.section_id, []).append(
                    SectionVideo(viz_id=v.id, video_url=v.video_url, concept=v.concept or "")
                )

        return PaperResponse(
            paper_id=paper.id,
            title=tex_to_text(paper.title),
            authors=paper.authors or [],
            abstract=normalize_display_text(paper.abstract, from_organizer=False),
            pdf_url=paper.pdf_url or f"https://arxiv.org/pdf/{paper.id}",
            html_url=paper.html_url,
            sections=[
                SectionResponse(
                    id=s.id,
                    title=tex_to_text(s.title),
                    # Normalized on the way out so the ~940 papers stored
                    # before the ingest-time rules render cleanly too.
                    content=normalize_display_text(s.content),
                    summary=normalize_display_text(s.summary) if s.summary else None,
                    level=s.level,
                    order_index=s.order_index,
                    equations=s.equations or [],
                    video_url=_first_video_url(section_videos.get(s.id)),
                    videos=section_videos.get(s.id, []),
                )
                for s in sections
            ],
            visualizations=[
                VisualizationResponse(
                    id=v.id,
                    section_id=v.section_id,
                    concept=v.concept,
                    video_url=v.video_url,
                    status=VisualizationStatus(v.status),
                )
                for v in visible_viz
            ],
            processed_at=paper.updated_at or paper.created_at or _utcnow_naive(),
        )

    raise HTTPException(
        status_code=404,
        detail=f"Paper '{arxiv_id}' not found. Try processing it first with POST /api/process"
    )


@router.get("/papers", response_model=PaperListResponse)
async def list_papers(db: AsyncSession = Depends(get_db)):
    """
    List all processed papers for the Explore gallery.

    ``visualization_count`` is the number of sections with a playable video
    (rows of any status used to be counted, so 84% of cards disagreed with
    what the page could show); ``status`` lets the gallery label in-flight
    papers and hide empty ones.
    """
    rows = await queries.list_paper_summaries(db)

    def _status(row: dict) -> str:
        # Pre-fix abstract-only ingests: not a paper, whatever videos were
        # made from it. Hidden until a request re-ingests it.
        if queries.is_stale(row["updated_at"] or row["created_at"], row["text_chars"]):
            return "processing" if row["processing"] else "stale"
        if row["playable_sections"] > 0:
            return "ready"
        return "processing" if row["processing"] else "empty"

    return PaperListResponse(
        papers=[
            PaperSummary(
                paper_id=row["paper_id"],
                title=tex_to_text(row["title"]),
                authors=row["authors"],
                visualization_count=row["playable_sections"],
                status=_status(row),
                processed_at=row["updated_at"] or row["created_at"] or _utcnow_naive(),
            )
            for row in rows
        ],
        total=len(rows),
    )


@router.get("/video/{video_id}")
async def get_video(video_id: str):
    """
    Get a rendered visualization video.

    Returns the actual video file if it exists locally,
    or redirects to the cloud URL (R2) if available.
    """
    # Try local file first
    video_path = get_video_path(video_id)
    if video_path and video_path.exists():
        return FileResponse(
            path=str(video_path),
            media_type="video/mp4",
            filename=f"{video_id}.mp4"
        )

    # Try cloud URL (R2 mode)
    cloud_url = get_video_url(video_id)
    if cloud_url and cloud_url.startswith("http"):
        return RedirectResponse(url=cloud_url, status_code=302)

    raise HTTPException(
        status_code=404,
        detail=f"Video '{video_id}' not found"
    )


@router.post("/render", response_model=RenderResponse)
async def render_manim(
    request: RenderRequest,
    x_render_secret: str | None = Header(default=None),
):
    """
    Test endpoint to render Manim code directly.

    This is for testing/development purposes only — it executes caller-supplied
    Python. It is disabled in production unless RENDER_API_SECRET is set and the
    caller presents it via the X-Render-Secret header. In production, rendering
    happens as part of the paper processing pipeline.
    """
    _authorize_render(x_render_secret)
    try:
        # Generate a unique video ID
        video_id = f"test_{uuid.uuid4().hex[:8]}"

        # Extract scene name for response
        scene_name = extract_scene_name(request.code)

        # Render the visualization
        video_url = await process_visualization(
            viz_id=video_id,
            manim_code=request.code,
            quality=request.quality
        )

        return RenderResponse(
            video_id=video_id,
            video_url=video_url,
            scene_name=scene_name,
            message=f"Successfully rendered {scene_name}"
        )

    except RuntimeError as e:
        raise HTTPException(
            status_code=500,
            detail=f"Rendering failed: {e!s}"
        ) from e
    except Exception:
        logger.exception("Unexpected error while rendering Manim code")
        raise HTTPException(
            status_code=500,
            detail="Internal error while rendering. See server logs.",
        ) from None


@router.post("/feedback", response_model=FeedbackResponse)
async def submit_feedback(
    request: FeedbackRequest,
    http_request: Request,
    db: AsyncSession = Depends(get_db),
):
    """
    Store viewer feedback.

    kind=video: a verdict on one rendered visualization — this is labeled
    ground truth the visual-QA judge can be calibrated against, so the viz
    must exist and carry a vote. kind=site: a free-text suggestion.
    """
    ip = client_ip(http_request)
    enforce(feedback_limiter, ip, "Too much feedback from this address. Try again later.",
            client_tag=ip_fingerprint(ip))

    paper_id = None
    if request.kind == "video":
        if not request.viz_id or not request.vote:
            raise HTTPException(
                status_code=422,
                detail="Video feedback requires viz_id and vote.",
            )
        viz = await queries.get_visualization(db, request.viz_id)
        if viz is None:
            raise HTTPException(status_code=404, detail="Visualization not found")
        paper_id = viz.paper_id
    elif not (request.comment and request.comment.strip()):
        raise HTTPException(
            status_code=422,
            detail="Site feedback requires a comment.",
        )

    await queries.create_feedback(
        db,
        kind=request.kind,
        viz_id=request.viz_id if request.kind == "video" else None,
        paper_id=paper_id,
        vote=request.vote if request.kind == "video" else None,
        # reason is the downvote category — meaningless on site rows.
        reason=request.reason if request.kind == "video" else None,
        comment=request.comment,
    )
    logger.info(
        "Feedback stored: kind=%s viz=%s vote=%s",
        request.kind, request.viz_id, request.vote,
    )
    return FeedbackResponse()


def _probe_manim() -> str:
    import subprocess

    try:
        manim_exe = os.getenv("MANIM_EXECUTABLE", "manim")
        result = subprocess.run(
            [manim_exe, "--version"],
            capture_output=True,
            text=True,
            timeout=5
        )
        if result.returncode == 0:
            version = result.stdout.strip().split("\n")[0]
            return f"available ({version})"
        detail = (result.stderr.strip() or result.stdout.strip()).splitlines()
        return f"error: {detail[-1][:200] if detail else 'command failed'}"
    except FileNotFoundError:
        return "not installed"
    except Exception as e:
        return f"error: {e!s}"


# `manim --version` is a whole interpreter start-up: ~1.5 CPU-s and ~175 MiB
# RSS per run (manim 0.19.2, measured locally 2026-10-08); App Insights has
# /api/health at p50 1,663 ms on the 2 vCPU API. health_check used to run it as
# a blocking subprocess.run on EVERY call, freezing every request on the API's
# one event loop (single uvicorn worker) meanwhile, for longer still at the
# planned 0.5 vCPU. Now it runs in a worker thread, one probe at a
# time (concurrent unauthenticated hits would otherwise each start a 175 MiB
# process on a 1 GiB replica), and a success is kept for the life of the
# process: the binary cannot change under a running container. PR #91's
# api/health.py does the same plus TTL caches; take that one when it lands.
_manim_available: str | None = None
_manim_probe_lock = asyncio.Lock()


async def _manim_status() -> str:
    global _manim_available  # noqa: PLW0603 — process-lifetime cache
    if _manim_available is not None:
        return _manim_available
    async with _manim_probe_lock:
        if _manim_available is not None:  # a concurrent caller just probed
            return _manim_available
        status = await asyncio.to_thread(_probe_manim)
        # Only a success is kept; a failure (incl. a timeout under CPU load)
        # is re-probed by the next call.
        if status.startswith("available"):
            _manim_available = status
        return status


@router.get("/health", response_model=HealthResponse)
async def health_check(db: AsyncSession = Depends(get_db)):
    """
    Health check endpoint.

    Returns status of the API and dependent services.
    """
    # Test database connection
    db_status = "connected"
    try:
        await db.execute(text("SELECT 1"))
    except Exception as e:
        db_status = f"error: {e!s}"

    # Test Manim availability (off the event loop, cached once it succeeds)
    manim_status = await _manim_status()

    # Test storage connectivity
    from rendering.storage import STORAGE_MODE, get_backend
    storage_status = "local"
    if STORAGE_MODE == "r2":
        backend = get_backend()
        if hasattr(backend, "check_connectivity"):
            try:
                # boto3 is synchronous: a slow or unreachable R2 would hold the
                # event loop for the whole connect timeout.
                reachable = await asyncio.to_thread(backend.check_connectivity)
                storage_status = "r2: connected" if reachable else "r2: unreachable"
            except Exception as e:
                storage_status = f"r2: error ({e})"
        else:
            storage_status = "r2: configured"

    # Check Modal configuration
    from rendering import RENDER_MODE
    modal_status = "not configured"
    if RENDER_MODE == "modal":
        modal_token = os.getenv("MODAL_TOKEN_ID")
        modal_status = "configured" if modal_token else "missing MODAL_TOKEN_ID"

    # When using Modal, manim doesn't need to be local
    if RENDER_MODE == "modal":
        all_healthy = db_status == "connected"
    else:
        all_healthy = db_status == "connected" and "available" in manim_status

    return HealthResponse(
        status="healthy" if all_healthy else "degraded",
        version="0.1.0",
        services={
            "database": db_status,
            "manim": manim_status if RENDER_MODE != "modal" else f"offloaded to modal ({manim_status})",
            "storage": storage_status,
            "redis": "not configured",
            "modal": modal_status
        }
    )
