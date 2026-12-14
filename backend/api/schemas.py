"""
Pydantic schemas defining the API contract between Team 3 (Backend) and Team 4 (Frontend).

These schemas are THE CONTRACT - Team 4 builds their frontend against these response formats.
"""

from datetime import UTC, datetime
from enum import Enum
from typing import Literal

from pydantic import BaseModel, Field, field_serializer, field_validator

# === Enums ===

class JobStatus(str, Enum):
    """Processing job status values."""
    queued = "queued"
    processing = "processing"
    completed = "completed"
    failed = "failed"


class VisualizationStatus(str, Enum):
    """Individual visualization rendering status."""
    pending = "pending"
    rendering = "rendering"
    complete = "complete"
    failed = "failed"


# === Request Schemas ===

class FeedbackRequest(BaseModel):
    """Request body for POST /api/feedback."""
    kind: Literal["video", "site"] = Field(..., description="What the feedback is about")
    viz_id: str | None = Field(None, max_length=64, description="Visualization id (required for kind=video)")
    vote: Literal["up", "down"] | None = Field(None, description="Verdict on the video (required for kind=video)")
    reason: str | None = Field(None, max_length=200, description="Short category, e.g. 'overlapping text'")
    comment: str | None = Field(None, max_length=2000, description="Free-text detail or suggestion")


class FeedbackResponse(BaseModel):
    """Response for POST /api/feedback."""
    status: str = "ok"


class ProcessRequest(BaseModel):
    """Request body for POST /api/process."""
    arxiv_id: str = Field(
        ...,
        description="arXiv paper ID (e.g., '1706.03762' or '1706.03762v1')",
        examples=["1706.03762", "2301.07041v2"]
    )

    @field_validator("arxiv_id")
    @classmethod
    def _canonical_arxiv_id(cls, value: str) -> str:
        """Reject non-arXiv identifiers before a job, a workflow and a
        daily-cap slot are spent on them (a medRxiv DOI path was accepted
        and failed at ingestion), and strip the version suffix: the paper is
        stored under the base id, and a versioned id ('0805.3898v2') used to
        crash generation with a None paper lookup."""
        from ingestion.arxiv_fetcher import ARXIV_ID_PATTERN, normalize_arxiv_id

        cleaned = value.strip().removeprefix("arXiv:").removeprefix("arxiv:").strip()
        if not ARXIV_ID_PATTERN.match(cleaned):
            raise ValueError(
                "Not an arXiv identifier. Expected forms: 1706.03762, 1706.03762v1, or cs/0123456"
            )
        return normalize_arxiv_id(cleaned)

    turnstile_token: str | None = Field(
        None, max_length=4096,
        description="Cloudflare Turnstile response token; required when the server has verification enabled",
    )


class GoogleSignInRequest(BaseModel):
    """Request body for POST /api/auth/google."""
    credential: str = Field(
        ..., min_length=1, max_length=8192,
        description="The ID token the Sign in with Google button hands the page",
    )


class AccountResponse(BaseModel):
    """The signed-in account and where it stands against its daily quota."""
    email: str
    unlimited: bool = Field(..., description="True when no per-account limit applies")
    daily_limit: int | None = Field(None, description="New papers per rolling 24 h; null = no limit")
    used: int = Field(..., description="New papers started in the last 24 h")
    remaining: int | None = Field(None, description="Papers left right now; null = no limit")
    next_available_in: int | None = Field(
        None, description="Seconds until a slot frees; set only when remaining is 0",
    )


class SessionResponse(BaseModel):
    """Response for POST /api/auth/google."""
    token: str = Field(..., description="Send as 'Authorization: Bearer <token>' on POST /api/process")
    expires_at: datetime
    account: AccountResponse


class AuthConfigResponse(BaseModel):
    """Response for GET /api/auth/config: what the page needs to offer sign-in."""
    google_client_id: str | None = Field(None, description="Null while sign-in is not configured")
    sign_in_required: bool = Field(..., description="True when starting a new paper needs a session")
    daily_limit: int | None = Field(
        None, description="Default new papers per account per rolling 24 h; null = no limit",
    )


class RenderRequest(BaseModel):
    """Request body for POST /api/render (test endpoint)."""
    code: str = Field(
        ...,
        description="Complete Manim Python code to render",
        examples=[
            "from manim import *\n\nclass TestScene(Scene):\n    def construct(self):\n        circle = Circle(color=BLUE)\n        self.play(Create(circle))\n        self.wait()"
        ]
    )
    quality: str = Field(
        default="low_quality",
        description="Render quality: low_quality, medium_quality, or high_quality"
    )


class RenderResponse(BaseModel):
    """Response for POST /api/render."""
    video_id: str = Field(..., description="ID of the rendered video")
    video_url: str = Field(..., description="URL to access the rendered video")
    scene_name: str = Field(..., description="Detected scene class name")
    message: str = Field(..., description="Status message")


# === Response Schemas ===

class ProcessResponse(BaseModel):
    """Response for POST /api/process."""
    job_id: str = Field(..., description="Unique job identifier for polling")
    arxiv_id: str = Field(..., description="The arXiv paper ID being processed")
    status: JobStatus = Field(..., description="Current job status")
    message: str = Field(..., description="Human-readable status message")


class StepInfo(BaseModel):
    """Individual processing step status."""
    name: str = Field(..., description="Step name (e.g., 'fetch_paper', 'render_videos')")
    status: str = Field(..., description="Step status: pending, in_progress, complete, failed")
    duration_ms: int | None = Field(None, description="Time taken in milliseconds, null if not started")


class StatusResponse(BaseModel):
    """Response for GET /api/status/{job_id}."""
    job_id: str
    arxiv_id: str
    status: JobStatus
    progress: float = Field(..., ge=0.0, le=1.0, description="Progress 0.0 to 1.0")
    current_step: str | None = Field(None, description="Current processing step description")
    sections_completed: int = Field(0, description="Number of sections processed")
    sections_total: int = Field(0, description="Total number of sections")
    steps_completed: list[StepInfo] = Field(default_factory=list, description="Detailed step-by-step progress")
    error: str | None = Field(None, description="Error message if status is failed")
    created_at: datetime
    estimated_completion: datetime | None = None


class SectionVideo(BaseModel):
    """One playable visualization attached to a section."""
    viz_id: str
    video_url: str
    concept: str


class SectionResponse(BaseModel):
    """Section data within a paper."""
    id: str
    title: str
    content: str
    summary: str | None = Field(None, description="LLM-formatted summary of the section content")
    level: int = Field(..., description="Heading level (1=H1, 2=H2, etc.)")
    order_index: int = Field(..., description="Order in which sections appear")
    equations: list[str] = Field(default_factory=list, description="LaTeX equations in this section")
    video_url: str | None = Field(None, description="First playable video (kept for older clients)")
    videos: list[SectionVideo] = Field(
        default_factory=list,
        description="ALL complete videos for this section, newest first — the pipeline routinely "
                    "assigns several concepts to one section and 22% of rendered videos were never shown",
    )


class VisualizationResponse(BaseModel):
    """Visualization data for a paper section."""
    id: str
    section_id: str | None = Field(None, description="ID of the section this visualization belongs to (null for orphaned rows)")
    concept: str = Field(..., description="Human-readable concept being visualized")
    video_url: str | None = Field(None, description="URL to rendered video, null if not ready")
    status: VisualizationStatus


class PaperResponse(BaseModel):
    """Response for GET /api/paper/{arxiv_id}."""
    paper_id: str = Field(..., description="arXiv paper ID")
    title: str
    authors: list[str]
    abstract: str
    pdf_url: str
    html_url: str | None = None
    sections: list[SectionResponse]
    visualizations: list[VisualizationResponse]
    processed_at: datetime

    @field_serializer("processed_at")
    def _ser_paper_processed_at(self, dt: datetime) -> str:
        return _as_utc_iso(dt)


class VideoResponse(BaseModel):
    """Response for GET /api/video/{video_id}."""
    video_id: str
    url: str = Field(..., description="Public URL to the video file")
    content_type: str = Field(default="video/mp4")


def _as_utc_iso(dt: datetime) -> str:
    """DB datetimes are naive UTC (backend convention); say so on the wire.
    JavaScript parses an offset-less ISO string as LOCAL time, which shifted
    Explore's dates by the viewer's UTC offset."""
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=UTC)
    return dt.isoformat()


class PaperSummary(BaseModel):
    """Summary of a paper for list endpoints."""
    paper_id: str
    title: str
    authors: list[str]
    visualization_count: int = Field(
        0, description="Sections that have a playable (complete) video — what the paper page can show"
    )
    status: Literal["ready", "processing", "empty", "stale"] = Field(
        "ready",
        description="ready = has playable videos; processing = a job is in flight; empty = nothing to show; stale = abstract-only ingest, hidden until re-processed",
    )
    processed_at: datetime

    @field_serializer("processed_at")
    def _ser_processed_at(self, dt: datetime) -> str:
        return _as_utc_iso(dt)


class PaperListResponse(BaseModel):
    """Response for GET /api/papers."""
    papers: list[PaperSummary]
    total: int


class HealthResponse(BaseModel):
    """Response for GET /api/health."""
    status: str = Field(..., description="'healthy' or 'unhealthy'")
    version: str
    services: dict[str, str] = Field(
        ...,
        description="Status of dependent services",
        examples=[{"database": "connected", "redis": "connected", "modal": "configured"}]
    )
