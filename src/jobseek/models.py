"""Pydantic data models shared across ingestion, diffing, scoring, and API layers."""

from __future__ import annotations

from datetime import datetime
from enum import Enum
from typing import Any

from pydantic import BaseModel, Field


class JobSource(str, Enum):
    """Supported job origin platforms."""

    JOBSDB = "jobsdb"
    LINKEDIN = "linkedin"
    CTGOODJOBS = "ctgoodjobs"
    GOOGLE_JOBS = "google_jobs"
    ATS_WATCHLIST = "ats_watchlist"
    BIG4 = "big4"
    EMAIL = "email"
    MANUAL = "manual"


class DiffStatus(str, Enum):
    """Classification of a job relative to prior snapshots."""

    NEW = "NEW"
    UPDATED = "UPDATED"
    REPOST = "REPOST"
    SEEN = "SEEN"
    CLOSED = "CLOSED"


class TriageStatus(str, Enum):
    """User triage workflow status."""

    UNREVIEWED = "unreviewed"
    SAVED = "saved"
    APPLIED = "applied"
    HIDDEN = "hidden"


class RawJobPosting(BaseModel):
    """Raw job record produced by any scraper, email parser, or browser capture."""

    source: str
    source_job_id: str
    url: str
    title: str
    company: str
    location: str = "Hong Kong"
    description: str = ""
    salary_text: str = ""
    employment_type: str = ""
    work_mode: str = ""
    posted_at: datetime | None = None
    posted_label: str = ""
    query_track_hint: str = ""
    raw_payload: dict[str, Any] = Field(default_factory=dict)


class SourceFetchReport(BaseModel):
    """Per-source execution status and counts from a fetch run."""

    source: str
    status: str = "ok"  # ok | blocked | rate_limited | auth_gated | empty | error
    message: str = ""
    fetched_count: int = 0
    new_count: int = 0
    updated_count: int = 0
    repost_count: int = 0
    seen_count: int = 0
    filtered_noise_count: int = 0
    filtered_stale_count: int = 0


class ScoreBreakdown(BaseModel):
    """Explainable breakdown of deterministic CV match score."""

    skill_points: int = 0
    track_points: int = 0
    seniority_points: int = 0
    domain_points: int = 0
    freshness_points: int = 0
    penalty_points: int = 0
    total: int = 0
    reasons: list[str] = Field(default_factory=list)


class JobSourceLink(BaseModel):
    """Source listing attached to a canonical job."""

    source: str
    source_job_id: str
    url: str
    title_raw: str
    company_raw: str
    posted_at: str | None = None
    first_seen_at: str
    last_seen_at: str
    is_active: bool = True


class JobSnapshotOut(BaseModel):
    """Historical snapshot of a canonical job."""

    id: int
    run_id: int
    source: str
    source_job_id: str
    captured_at: str
    diff_event: str
    title: str
    salary_text: str = ""
    posted_at: str | None = None
    description_text: str = ""


class CanonicalJobOut(BaseModel):
    """Full canonical job representation served to the UI and CLI."""

    id: int
    canonical_key: str
    title: str
    normalized_title: str
    company: str
    normalized_company: str
    location: str
    primary_track: str
    tracks: list[str] = Field(default_factory=list)
    salary_text: str = ""
    employment_type: str = ""
    work_mode: str = ""
    min_yoe: float | None = None
    max_yoe: float | None = None
    posted_at: str | None = None
    first_seen_at: str
    last_seen_at: str
    diff_status: str
    repost_count: int = 0
    previous_seen_at: str | None = None
    is_active: bool = True
    is_stale: bool = False
    is_noise: bool = False
    noise_reason: str = ""
    is_agency: bool = False
    agency_reason: str = ""
    fit_score: int = 0
    score_breakdown: ScoreBreakdown = Field(default_factory=ScoreBreakdown)
    matched_skills: list[str] = Field(default_factory=list)
    missing_skills: list[str] = Field(default_factory=list)
    description_text: str = ""
    previous_description_text: str = ""
    changed_fields: list[str] = Field(default_factory=list)
    triage_status: str = "unreviewed"
    application_stage: str = ""
    applied_at: str | None = None
    notes: str = ""
    cv_variant_used: str = ""
    referral_status: str = ""
    referral_contact: str = ""
    is_demo: bool = False
    sources: list[JobSourceLink] = Field(default_factory=list)


class RunOut(BaseModel):
    """Fetch/ingestion run summary."""

    id: int
    started_at: str
    completed_at: str | None = None
    trigger_type: str
    sources: list[str] = Field(default_factory=list)
    status: str
    summary: dict[str, Any] = Field(default_factory=dict)
    is_demo: bool = False


class DashboardStatsOut(BaseModel):
    """Top-level counts for daily triage tabs."""

    new_today: int = 0
    updated: int = 0
    reposts: int = 0
    saved: int = 0
    applied: int = 0
    filtered: int = 0
    all_active: int = 0
    closed: int = 0
    last_run: RunOut | None = None
    has_demo_data: bool = False
