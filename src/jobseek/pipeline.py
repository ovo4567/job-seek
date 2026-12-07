"""Ingestion and diff orchestration pipeline."""

from __future__ import annotations

import json
from datetime import UTC, datetime
from typing import Any

from jobseek.config import AppSettings, ProfileConfig
from jobseek.connectors.base import BaseConnector
from jobseek.connectors.browser_ingest import BrowserIngestPayload, normalize_browser_payload
from jobseek.connectors.ctgoodjobs import CTgoodjobsConnector
from jobseek.connectors.email_parser import (
    fetch_imap_alert_emails,
    parse_alert_html,
    parse_alert_text,
    parse_eml_bytes,
)
from jobseek.connectors.google_jobs import GoogleJobsConnector
from jobseek.connectors.jobsdb import JobsDBConnector
from jobseek.connectors.linkedin import LinkedInConnector
from jobseek.db import Database
from jobseek.diff_engine import DiffEngine
from jobseek.matcher import JobMatcher
from jobseek.models import RawJobPosting, SourceFetchReport
from jobseek.normalize import normalize_company, normalize_title, parse_posted_datetime
from jobseek.notify import format_digest_text, send_macos_notification, send_telegram_digest


def build_connectors(
    profile: ProfileConfig,
    sources: list[str] | None = None,
    db: Database | None = None,
    settings: AppSettings | None = None,
) -> dict[str, BaseConnector]:
    """Instantiate enabled live job board connectors."""
    wanted = [s.lower() for s in (sources or profile.search.sources)]
    available: dict[str, type[BaseConnector]] = {
        "jobsdb": JobsDBConnector,
        "linkedin": LinkedInConnector,
        "ctgoodjobs": CTgoodjobsConnector,
        "google_jobs": GoogleJobsConnector,
    }
    connectors: dict[str, BaseConnector] = {}
    for name in wanted:
        if name not in available:
            continue
        known_ids = db.get_enriched_source_job_ids(name) if db else None
        if name == "google_jobs":
            connectors[name] = GoogleJobsConnector(
                profile,
                known_enriched_ids=known_ids,
                settings=settings,
            )
        else:
            connectors[name] = available[name](
                profile,
                known_enriched_ids=known_ids,
            )
    return connectors


class JobPipeline:
    """Coordinates connectors, importers, normalization, diffing, scoring, and notifications."""

    def __init__(
        self,
        db: Database,
        profile: ProfileConfig,
        settings: AppSettings,
    ) -> None:
        self.db = db
        self.profile = profile
        self.settings = settings
        self.matcher = JobMatcher(profile)
        self.diff_engine = DiffEngine(db=db, profile=profile, evaluator=self.matcher)

    async def run_live_fetch(
        self,
        *,
        sources: list[str] | None = None,
        trigger_type: str = "manual",
        notify: bool = False,
    ) -> dict[str, Any]:
        """Run configured live connectors, diff results, and persist run summary."""
        connectors = build_connectors(
            self.profile,
            sources=sources,
            db=self.db,
            settings=self.settings,
        )
        source_names = list(connectors.keys())
        run_id = self.db.create_run(trigger_type=trigger_type, sources=source_names)

        all_postings: list[RawJobPosting] = []
        reports: dict[str, SourceFetchReport] = {}
        clean_sweeps: dict[str, set[str]] = {}

        for name, connector in connectors.items():
            outcome = await connector.fetch()
            reports[name] = outcome.report
            all_postings.extend(outcome.postings)
            if outcome.clean_sweep and outcome.postings:
                clean_sweeps[name] = {p.source_job_id for p in outcome.postings}

        reports = self.diff_engine.ingest_batch(
            all_postings,
            run_id=run_id,
            source_reports=reports,
        )

        closed_total = 0
        for src, seen_ids in clean_sweeps.items():
            closed_total += self.diff_engine.reconcile_closed_jobs(
                source=src,
                seen_source_job_ids=seen_ids,
                run_id=run_id,
            )

        summary = self._summarize_reports(reports, closed_count=closed_total)
        statuses = {r.status for r in reports.values()}
        active_statuses = {st for st in statuses if st != "unconfigured"}
        if not statuses:
            run_status = "completed"
        elif not active_statuses:
            run_status = "partial"
        elif active_statuses <= {"ok", "empty"}:
            run_status = "completed"
        elif any(st in ("ok", "partial") for st in active_statuses):
            run_status = "partial"
        else:
            run_status = "partial" if summary["new"] or summary["seen"] else "failed"

        self.db.finish_run(run_id=run_id, status=run_status, summary=summary)

        if notify:
            await self._send_notifications(summary)

        return {"run_id": run_id, "status": run_status, "summary": summary}

    def ingest_postings(
        self,
        postings: list[RawJobPosting],
        *,
        trigger_type: str,
        sources: list[str] | None = None,
        now: datetime | None = None,
        is_demo: bool = False,
    ) -> dict[str, Any]:
        """Ingest pre-parsed RawJobPosting records (email, bookmarklet, CLI import, or demo)."""
        inferred_sources = sources or sorted({p.source for p in postings}) or [trigger_type]
        run_id = self.db.create_run(
            trigger_type=trigger_type,
            sources=inferred_sources,
            started_at=(now or datetime.now(UTC)).isoformat(),
            is_demo=is_demo,
        )
        reports = self.diff_engine.ingest_batch(
            postings,
            run_id=run_id,
            now=now,
            is_demo=is_demo,
        )
        summary = self._summarize_reports(reports)
        self.db.finish_run(
            run_id=run_id,
            status="completed",
            summary=summary,
            completed_at=(now or datetime.now(UTC)).isoformat(),
        )
        return {"run_id": run_id, "status": "completed", "summary": summary}

    def ingest_browser_capture(self, payload: BrowserIngestPayload) -> dict[str, Any]:
        """Normalize and ingest jobs sent from the browser bookmarklet or JSON paste."""
        postings = normalize_browser_payload(payload)
        return self.ingest_postings(postings, trigger_type="bookmarklet")

    def ingest_eml_bytes(self, raw_bytes: bytes) -> dict[str, Any]:
        """Parse an uploaded .eml alert file and ingest its jobs."""
        postings = parse_eml_bytes(raw_bytes)
        return self.ingest_postings(postings, trigger_type="email")

    def ingest_raw_alert_content(self, content: str) -> dict[str, Any]:
        """Parse pasted HTML or plain-text job alert content."""
        if "<a" in content.lower() or "<html" in content.lower():
            postings = parse_alert_html(content)
        else:
            postings = parse_alert_text(content)
        return self.ingest_postings(postings, trigger_type="email")

    def ingest_imap(self) -> dict[str, Any]:
        """Sync recent job alert emails via IMAP configured in AppSettings."""
        postings = fetch_imap_alert_emails(
            host=self.settings.imap_host,
            port=self.settings.imap_port,
            username=self.settings.imap_username,
            password=self.settings.imap_password,
            folder=self.settings.imap_folder,
        )
        return self.ingest_postings(postings, trigger_type="email")

    def re_evaluate_existing_jobs(self) -> int:
        """Re-run matcher scoring, noise, and stale checks across all stored jobs."""
        now = datetime.now(UTC)
        muted = self.db.get_muted_company_set()
        updated = 0
        with self.db.connect() as conn:
            rows = conn.execute("SELECT * FROM canonical_jobs").fetchall()
            for row in rows:
                posted_dt = parse_posted_datetime(row["posted_at"], now=now) if row["posted_at"] else None
                eval_res = self.matcher.evaluate(
                    title=str(row["title"]),
                    company=str(row["company"]),
                    location=str(row["location"]),
                    description=str(row["description_text"]),
                    min_yoe=row["min_yoe"],
                    max_yoe=row["max_yoe"],
                    posted_at=posted_dt,
                    query_track_hint=str(row["primary_track"]),
                    muted_companies=muted,
                    now=now,
                )
                conn.execute(
                    """
                    UPDATE canonical_jobs
                    SET normalized_title = ?,
                        normalized_company = ?,
                        primary_track = ?,
                        tracks_json = ?,
                        is_stale = ?,
                        is_noise = ?,
                        noise_reason = ?,
                        fit_score = ?,
                        score_breakdown_json = ?,
                        matched_skills_json = ?,
                        missing_skills_json = ?
                    WHERE id = ?
                    """,
                    (
                        normalize_title(str(row["title"])),
                        normalize_company(str(row["company"])),
                        eval_res["primary_track"],
                        json.dumps(eval_res["tracks"]),
                        1 if eval_res["is_stale"] else 0,
                        1 if eval_res["is_noise"] else 0,
                        eval_res["noise_reason"],
                        eval_res["fit_score"],
                        json.dumps(eval_res["score_breakdown"].model_dump()),
                        json.dumps(eval_res["matched_skills"]),
                        json.dumps(eval_res["missing_skills"]),
                        int(row["id"]),
                    ),
                )
                updated += 1
        return updated

    async def _send_notifications(self, summary: dict[str, Any]) -> None:
        new_jobs = self.db.query_jobs(tab="new", sort="fit_score", limit=20)
        digest = format_digest_text(new_jobs, updated_count=summary.get("updated", 0))
        send_macos_notification(
            "JobSeek Daily Diff",
            f"{len(new_jobs)} new matching HK jobs ({summary.get('repost', 0)} reposts caught).",
        )
        await send_telegram_digest(self.settings, digest)

    @staticmethod
    def _summarize_reports(
        reports: dict[str, SourceFetchReport],
        *,
        closed_count: int = 0,
    ) -> dict[str, Any]:
        return {
            "fetched": sum(r.fetched_count for r in reports.values()),
            "new": sum(r.new_count for r in reports.values()),
            "updated": sum(r.updated_count for r in reports.values()),
            "repost": sum(r.repost_count for r in reports.values()),
            "seen": sum(r.seen_count for r in reports.values()),
            "filtered_noise": sum(r.filtered_noise_count for r in reports.values()),
            "filtered_stale": sum(r.filtered_stale_count for r in reports.values()),
            "closed": closed_count,
            "sources": {name: rep.model_dump() for name, rep in reports.items()},
        }
