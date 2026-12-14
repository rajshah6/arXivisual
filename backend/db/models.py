"""
SQLAlchemy database models for ArXiviz.

Models:
- Paper: arXiv paper metadata
- Section: Paper sections/chapters
- Visualization: Manim visualizations for sections
- ProcessingJob: Background processing job status
- User: a signed-in account (who may start new papers, and how many a day)
- JobOwner: which account started which job
"""

from datetime import datetime

from sqlalchemy import (
    JSON,
    Boolean,
    Column,
    DateTime,
    Float,
    ForeignKey,
    Integer,
    String,
    Text,
    UniqueConstraint,
)
from sqlalchemy.orm import declarative_base, relationship

Base = declarative_base()


class Paper(Base):
    """ArXiv paper metadata."""
    __tablename__ = "papers"

    id = Column(String, primary_key=True)  # arxiv_id (e.g., "1706.03762")
    title = Column(String, nullable=False)
    authors = Column(JSON)  # List of author names
    abstract = Column(Text)
    pdf_url = Column(String)
    html_url = Column(String, nullable=True)
    created_at = Column(DateTime, default=datetime.utcnow)
    updated_at = Column(DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)

    # Relationships
    sections = relationship("Section", back_populates="paper", cascade="all, delete-orphan")
    visualizations = relationship("Visualization", back_populates="paper", cascade="all, delete-orphan")
    jobs = relationship("ProcessingJob", back_populates="paper", cascade="all, delete-orphan")


class Section(Base):
    """Paper section/chapter."""
    __tablename__ = "sections"

    id = Column(String, primary_key=True)
    paper_id = Column(String, ForeignKey("papers.id"), nullable=False)
    title = Column(String, nullable=False)
    content = Column(Text)
    summary = Column(Text, nullable=True)  # LLM-formatted summary
    level = Column(Integer, default=1)  # Heading level (1=H1, 2=H2, etc.)
    order_index = Column(Integer, default=0)  # Order in paper
    equations = Column(JSON, default=list)  # List of LaTeX equation strings
    figures = Column(JSON, default=list)  # List of figure dicts from ingestion
    tables = Column(JSON, default=list)  # List of table dicts from ingestion

    # Relationships
    paper = relationship("Paper", back_populates="sections")


class Visualization(Base):
    """Manim visualization for a paper section."""
    __tablename__ = "visualizations"

    id = Column(String, primary_key=True)
    paper_id = Column(String, ForeignKey("papers.id"), nullable=False)
    section_id = Column(String, ForeignKey("sections.id"), nullable=True)
    concept = Column(String, nullable=False)  # Human-readable concept name
    storyboard = Column(JSON, nullable=True)  # Animation storyboard data
    manim_code = Column(Text, nullable=True)  # Generated Manim Python code
    video_url = Column(String, nullable=True)  # URL to rendered video
    status = Column(String, default="pending")  # pending, rendering, complete, failed
    error = Column(Text, nullable=True)  # Error message if failed
    created_at = Column(DateTime, default=datetime.utcnow)

    # Relationships
    paper = relationship("Paper", back_populates="visualizations")


class Feedback(Base):
    """Viewer feedback: a per-video verdict (the labeled data the visual QA
    loop can be calibrated against) or a site-level suggestion."""
    __tablename__ = "feedback"

    id = Column(String, primary_key=True)  # fb_<hex>
    kind = Column(String, nullable=False)  # "video" | "site"
    viz_id = Column(String, ForeignKey("visualizations.id"), nullable=True)
    paper_id = Column(String, nullable=True)  # denormalized for easy grouping
    vote = Column(String, nullable=True)  # "up" | "down" (video kind only)
    reason = Column(String, nullable=True)  # short category, e.g. "overlapping text"
    comment = Column(Text, nullable=True)
    created_at = Column(DateTime, default=datetime.utcnow)


class ProcessingJob(Base):
    """Background processing job for paper pipeline."""
    __tablename__ = "processing_jobs"

    id = Column(String, primary_key=True)
    paper_id = Column(String, ForeignKey("papers.id"), nullable=True)
    # The requested paper, set at creation. paper_id stays NULL until ingest
    # links it (FK), so without this a job still waiting in the queue could
    # not be found by paper and a retry started a second job. No FK on
    # purpose: the papers row does not exist yet.
    arxiv_id = Column(String, nullable=True, index=True)
    status = Column(String, default="queued")  # queued, processing, completed, failed
    progress = Column(Float, default=0.0)  # 0.0 to 1.0
    sections_completed = Column(Integer, default=0)
    sections_total = Column(Integer, default=0)
    current_step = Column(String, nullable=True)  # Human-readable current step
    error = Column(Text, nullable=True)  # Error message if failed
    created_at = Column(DateTime, default=datetime.utcnow)
    completed_at = Column(DateTime, nullable=True)

    # Relationships
    paper = relationship("Paper", back_populates="jobs")


class User(Base):
    """A signed-in account. The per-person quota on new papers hangs on this
    row (api/auth.py signs people in; api/throttle.py reads the limits)."""
    __tablename__ = "users"
    __table_args__ = (UniqueConstraint("provider", "subject", name="uq_users_provider_subject"),)

    id = Column(String, primary_key=True)  # usr_<hex>
    provider = Column(String, nullable=False)  # "google"
    # The provider's stable account id (Google's `sub`). Identity is
    # (provider, subject), never the email: addresses get renamed and aliased.
    subject = Column(String, nullable=False)
    # Lowercased, provider-verified. Kept so access can be granted by hand
    # (tools/account_access.py); never logged and never sent to analytics.
    email = Column(String, nullable=False, index=True)
    # New papers per rolling 24 h. NULL = the default
    # (RATE_LIMIT_PROCESS_PER_USER_DAILY); ignored when `unlimited`.
    daily_limit = Column(Integer, nullable=True)
    unlimited = Column(Boolean, nullable=False, default=False)
    disabled = Column(Boolean, nullable=False, default=False)
    created_at = Column(DateTime, default=datetime.utcnow)
    last_login_at = Column(DateTime, nullable=True)


class JobOwner(Base):
    """Which account started a job: the durable input to the per-account quota.

    Its own table rather than a ``processing_jobs.user_id`` column. A column
    would work too (``db/connection.py`` adds them: ``_ADDED_COLUMNS``), but
    this keeps the account out of the jobs table altogether: the worker never
    loads it, recording owners needs no ALTER on the table every status poll
    reads, and removing a person's records (``queries.delete_user``) is
    deleting rows here — job and paper rows hold nothing about who asked.
    """
    __tablename__ = "job_owners"

    job_id = Column(String, ForeignKey("processing_jobs.id", ondelete="CASCADE"), primary_key=True)
    user_id = Column(String, ForeignKey("users.id"), nullable=False, index=True)
