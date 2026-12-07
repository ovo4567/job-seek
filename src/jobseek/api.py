"""FastAPI backend serving the JobSeek REST API and static dashboard."""

from __future__ import annotations

from pathlib import Path
from typing import Annotated, Any

from fastapi import FastAPI, File, HTTPException, Query, Request, UploadFile
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from jobseek.config import AppSettings, ProfileConfig, load_profile, save_profile
from jobseek.connectors.browser_ingest import BrowserIngestPayload, build_bookmarklet_code
from jobseek.connectors.google_jobs import GoogleJobsConnector
from jobseek.db import Database
from jobseek.demo import seed_demo_snapshots
from jobseek.diff_engine import compute_line_diff
from jobseek.matcher import analyze_job_with_llm
from jobseek.models import CanonicalJobOut, DashboardStatsOut, JobSnapshotOut, RunOut
from jobseek.normalize import normalize_company
from jobseek.pipeline import JobPipeline

STATIC_DIR = Path(__file__).resolve().parent / "static"


class TriageUpdateRequest(BaseModel):
    """Patch body for updating a job's triage status, stage, or notes."""

    triage_status: str | None = None
    application_stage: str | None = None
    notes: str | None = None
    is_noise: bool | None = None


class FetchTriggerRequest(BaseModel):
    """Trigger live fetch across selected job boards."""

    sources: list[str] | None = None
    notify: bool = False


class MuteCompanyRequest(BaseModel):
    """Mute all listings from a given company."""

    company_name: str
    reason: str = "Muted by user"


class RawAlertTextRequest(BaseModel):
    """Raw HTML or plain text copied from an alert email."""

    content: str = Field(..., min_length=10)


class JobDetailResponse(BaseModel):
    """Detailed job view including snapshot history and computed line diff."""

    job: CanonicalJobOut
    snapshots: list[JobSnapshotOut] = Field(default_factory=list)
    diff_chunks: list[dict[str, str]] = Field(default_factory=list)


def create_app(settings: AppSettings | None = None) -> FastAPI:
    """Create and configure the FastAPI application instance."""
    resolved_settings = settings or AppSettings()
    db = Database(resolved_settings.resolved_db_path)

    app = FastAPI(title="JobSeek", version="0.1.0")
    app.add_middleware(
        CORSMiddleware,
        allow_origins=[
            "https://hk.jobsdb.com",
            "https://www.linkedin.com",
            "https://hk.linkedin.com",
            "https://www.ctgoodjobs.hk",
            "https://jobs.ctgoodjobs.hk",
            "https://www.google.com",
            "https://www.google.com.hk",
            "http://127.0.0.1:8000",
            "http://localhost:8000",
        ],
        allow_credentials=False,
        allow_methods=["GET", "POST", "PATCH", "PUT", "DELETE", "OPTIONS"],
        allow_headers=["*"],
    )

    app.state.settings = resolved_settings
    app.state.db = db

    def get_profile() -> ProfileConfig:
        return load_profile(resolved_settings.resolved_profile_path)

    def get_pipeline() -> JobPipeline:
        return JobPipeline(db=db, profile=get_profile(), settings=resolved_settings)

    if STATIC_DIR.exists():
        app.mount("/static", StaticFiles(directory=STATIC_DIR), name="static")

    @app.get("/", include_in_schema=False)
    async def index() -> FileResponse:
        return FileResponse(STATIC_DIR / "index.html")

    @app.get("/api/health")
    async def health() -> dict[str, Any]:
        google_provider = ""
        if resolved_settings.google_jobs_provider.strip().lower() == "searchapi" and resolved_settings.searchapi_api_key:
            google_provider = "searchapi"
        elif resolved_settings.serpapi_api_key:
            google_provider = "serpapi"
        elif resolved_settings.searchapi_api_key:
            google_provider = "searchapi"
        return {
            "status": "ok",
            "db_path": str(resolved_settings.resolved_db_path),
            "llm_configured": bool(resolved_settings.llm_api_key),
            "imap_configured": bool(
                resolved_settings.imap_host and resolved_settings.imap_username and resolved_settings.imap_password
            ),
            "telegram_configured": bool(
                resolved_settings.telegram_bot_token and resolved_settings.telegram_chat_id
            ),
            "google_jobs_api_configured": bool(google_provider),
            "google_jobs_provider": google_provider,
        }

    @app.get("/api/stats", response_model=DashboardStatsOut)
    async def stats() -> DashboardStatsOut:
        return db.get_dashboard_stats()

    @app.get("/api/jobs", response_model=list[CanonicalJobOut])
    async def list_jobs(
        tab: str = Query(default="new"),
        track: str | None = Query(default=None),
        source: str | None = Query(default=None),
        search: str | None = Query(default=None),
        min_score: int | None = Query(default=None),
        max_yoe: float | None = Query(default=None),
        max_age_days: int | None = Query(default=None),
        sort: str = Query(default="fit_score"),
        limit: int = Query(default=200, ge=1, le=500),
    ) -> list[CanonicalJobOut]:
        return db.query_jobs(
            tab=tab,
            track=track,
            source=source,
            search=search,
            min_score=min_score,
            max_yoe=max_yoe,
            max_age_days=max_age_days,
            sort=sort,
            limit=limit,
        )

    @app.get("/api/jobs/{job_id}", response_model=JobDetailResponse)
    async def get_job_detail(job_id: int) -> JobDetailResponse:
        job = db.get_job(job_id)
        if job is None:
            raise HTTPException(status_code=404, detail="Job not found")
        snapshots = db.get_job_snapshots(job_id)
        diff_chunks = (
            compute_line_diff(job.previous_description_text, job.description_text)
            if job.previous_description_text
            else []
        )
        return JobDetailResponse(job=job, snapshots=snapshots, diff_chunks=diff_chunks)

    @app.patch("/api/jobs/{job_id}", response_model=CanonicalJobOut)
    async def patch_job(job_id: int, body: TriageUpdateRequest) -> CanonicalJobOut:
        if body.triage_status is not None and body.triage_status not in (
            "unreviewed",
            "saved",
            "applied",
            "hidden",
        ):
            raise HTTPException(status_code=400, detail="Invalid triage_status")
        updated = db.update_job_triage(
            job_id,
            triage_status=body.triage_status,
            application_stage=body.application_stage,
            notes=body.notes,
            is_noise=body.is_noise,
        )
        if updated is None:
            raise HTTPException(status_code=404, detail="Job not found")
        return updated

    @app.post("/api/jobs/{job_id}/analyze", response_model=CanonicalJobOut)
    async def analyze_job(job_id: int) -> CanonicalJobOut:
        job = db.get_job(job_id)
        if job is None:
            raise HTTPException(status_code=404, detail="Job not found")
        try:
            summary = await analyze_job_with_llm(job, get_profile(), resolved_settings)
        except RuntimeError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        except Exception as exc:
            raise HTTPException(status_code=502, detail=f"LLM analysis failed: {exc}") from exc
        updated = db.save_llm_summary(job_id, summary)
        assert updated is not None
        return updated

    @app.post("/api/jobs/mark-all-seen")
    async def mark_all_seen() -> dict[str, int]:
        count = db.mark_all_new_seen()
        return {"updated": count}

    @app.get("/api/companies/muted")
    async def get_muted_companies() -> list[dict[str, str]]:
        return db.list_muted_companies()

    @app.post("/api/companies/mute")
    async def mute_company(body: MuteCompanyRequest) -> dict[str, str]:
        norm = normalize_company(body.company_name)
        if not norm:
            raise HTTPException(status_code=400, detail="Invalid company name")
        db.mute_company(norm, body.company_name.strip(), body.reason)
        return {"company_normalized": norm, "status": "muted"}

    @app.delete("/api/companies/mute/{company_normalized}")
    async def unmute_company(company_normalized: str) -> dict[str, str]:
        db.unmute_company(company_normalized)
        return {"company_normalized": company_normalized, "status": "unmuted"}

    @app.get("/api/runs", response_model=list[RunOut])
    async def list_runs() -> list[RunOut]:
        return db.list_runs(limit=25)

    @app.post("/api/runs/fetch")
    async def trigger_fetch(body: FetchTriggerRequest | None = None) -> dict[str, Any]:
        req = body or FetchTriggerRequest()
        pipeline = get_pipeline()
        return await pipeline.run_live_fetch(
            sources=req.sources,
            trigger_type="manual",
            notify=req.notify,
        )

    @app.post("/api/ingest/browser")
    async def ingest_browser(payload: BrowserIngestPayload) -> dict[str, Any]:
        if not payload.jobs:
            raise HTTPException(status_code=400, detail="No jobs provided in capture payload")
        res = get_pipeline().ingest_browser_capture(payload)
        return {"run_id": res["run_id"], **res["summary"]}

    @app.post("/api/ingest/email-upload")
    async def ingest_email_file(file: Annotated[UploadFile, File(...)]) -> dict[str, Any]:
        raw_bytes = await file.read()
        if not raw_bytes:
            raise HTTPException(status_code=400, detail="Empty file uploaded")
        res = get_pipeline().ingest_eml_bytes(raw_bytes)
        return {"run_id": res["run_id"], **res["summary"]}

    @app.post("/api/ingest/email-text")
    async def ingest_email_text(body: RawAlertTextRequest) -> dict[str, Any]:
        res = get_pipeline().ingest_raw_alert_content(body.content)
        return {"run_id": res["run_id"], **res["summary"]}

    @app.post("/api/ingest/imap")
    async def ingest_imap() -> dict[str, Any]:
        try:
            res = get_pipeline().ingest_imap()
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        except Exception as exc:
            raise HTTPException(status_code=502, detail=f"IMAP sync failed: {exc}") from exc
        return {"run_id": res["run_id"], **res["summary"]}

    @app.get("/api/bookmarklet")
    async def get_bookmarklet(request: Request) -> dict[str, Any]:
        origin = str(request.base_url).rstrip("/")
        return {
            "bookmarklet": build_bookmarklet_code(origin),
            "origin": origin,
            "google_jobs_links": GoogleJobsConnector.build_quick_launch_links(
                get_profile(),
                hl=resolved_settings.google_jobs_hl,
                gl=resolved_settings.google_jobs_gl,
            ),
        }

    @app.post("/api/demo/seed")
    async def seed_demo() -> dict[str, Any]:
        return seed_demo_snapshots(get_pipeline())

    @app.delete("/api/demo")
    async def clear_demo() -> dict[str, int]:
        return db.clear_demo_data()

    @app.get("/api/profile", response_model=ProfileConfig)
    async def read_profile() -> ProfileConfig:
        return get_profile()

    @app.put("/api/profile")
    async def update_profile(profile: ProfileConfig) -> dict[str, Any]:
        save_profile(resolved_settings.resolved_profile_path, profile)
        re_evaluated = JobPipeline(
            db=db,
            profile=profile,
            settings=resolved_settings,
        ).re_evaluate_existing_jobs()
        return {"status": "saved", "re_evaluated": re_evaluated, "profile": profile.model_dump()}

    return app


app = create_app()
