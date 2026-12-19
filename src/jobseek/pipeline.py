"""Ingestion and diff orchestration pipeline."""

from __future__ import annotations

import asyncio
import json
from datetime import UTC, datetime
from typing import Any

from jobseek.config import AppSettings, ProfileConfig
from jobseek.connectors.ats_watchlist import ATSWatchlistConnector
from jobseek.connectors.base import BaseConnector
from jobseek.connectors.big4 import Big4Connector
from jobseek.connectors.browser_ingest import BrowserIngestPayload, normalize_browser_payload
from jobseek.connectors.ctgoodjobs import CTgoodjobsConnector
from jobseek.connectors.email_parser import (
    fetch_imap_alert_emails,
    parse_alert_html,
    parse_alert_text,
    parse_eml_bytes,
)
from jobseek.connectors.jobsdb import JobsDBConnector
from jobseek.connectors.linkedin import LinkedInConnector
from jobseek.db import Database
from jobseek.diff_engine import DiffEngine
from jobseek.matcher import JobMatcher
from jobseek.models import RawJobPosting, SourceFetchReport
from jobseek.normalize import (
    HK_TZ,
    clean_title_display,
    compute_content_hash,
    detect_employment_type,
    detect_work_mode,
    extract_yoe,
    normalize_company,
    normalize_title,
    parse_posted_datetime,
)
from jobseek.notify import send_macos_notification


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
        "ats_watchlist": ATSWatchlistConnector,
        "big4": Big4Connector,
    }
    connectors: dict[str, BaseConnector] = {}
    for name in wanted:
        if name not in available:
            continue
        known_ids = db.get_enriched_source_job_ids(name) if db else None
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

        if connectors:
            outcomes = await asyncio.gather(*(c.fetch() for c in connectors.values()))
            for name, outcome in zip(connectors.keys(), outcomes, strict=True):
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

    async def enrich_job(
        self,
        job_id: int,
        *,
        blocked_sources: set[str] | None = None,
    ) -> dict[str, Any] | None:
        """Fetch full JD details on demand for a single stored job and re-score it."""
        job = self.db.get_job(job_id)
        if job is None:
            return None

        connectors = build_connectors(
            self.profile,
            sources=["jobsdb", "ctgoodjobs", "linkedin", "big4"],
            settings=self.settings,
        )
        priority_order = {"big4": 0, "jobsdb": 1, "ctgoodjobs": 2, "linkedin": 3}
        candidates = sorted(
            (s for s in job.sources if s.source in connectors),
            key=lambda s: (0 if s.is_active else 1, priority_order.get(s.source, 9)),
        )
        if not candidates:
            return {
                "status": "unsupported",
                "message": "No live-enrichable source URL for this job.",
                "job": job,
            }

        chosen = None
        for cand in candidates:
            if blocked_sources and cand.source in blocked_sources:
                continue
            chosen = cand
            break
        if chosen is None:
            return {
                "status": "blocked",
                "message": "Enrichable source(s) are currently rate-limited or blocked.",
                "job": job,
            }

        res = await connectors[chosen.source].enrich_single(chosen.url, chosen.source_job_id)
        status = str(res.get("status") or "error")
        if status != "ok":
            if status in ("blocked", "rate_limited", "auth_gated") and blocked_sources is not None:
                blocked_sources.add(chosen.source)
            return {
                "status": status,
                "message": str(res.get("message") or ""),
                "source": chosen.source,
                "job": job,
            }

        new_desc = str(res.get("description") or "").strip()
        new_sal = str(res.get("salary_text") or "").strip()
        new_posted = res.get("posted_at")

        effective_desc = new_desc if len(new_desc) > len(job.description_text) else job.description_text
        effective_sal = job.salary_text or new_sal
        posted_dt = new_posted or (parse_posted_datetime(job.posted_at) if job.posted_at else None)
        posted_iso = posted_dt.isoformat() if posted_dt else job.posted_at

        desc_improved = len(effective_desc) > len(job.description_text)
        sal_improved = bool(new_sal and not job.salary_text)
        if not desc_improved and not sal_improved:
            return {
                "status": "unchanged",
                "message": "Fetched page did not contain a fuller description.",
                "source": chosen.source,
                "job": job,
            }

        min_yoe, max_yoe = extract_yoe(job.title, effective_desc)
        work_mode = job.work_mode or detect_work_mode(f"{job.title}\n{effective_desc}")
        emp_type = detect_employment_type(job.title, effective_desc, job.employment_type)
        now = datetime.now(UTC)
        muted = self.db.get_muted_company_set()

        eval_res = self.matcher.evaluate(
            title=job.title,
            company=job.company,
            location=job.location,
            description=effective_desc,
            min_yoe=min_yoe if min_yoe is not None else job.min_yoe,
            max_yoe=max_yoe if max_yoe is not None else job.max_yoe,
            posted_at=posted_dt,
            query_track_hint=job.primary_track,
            muted_companies=muted,
            now=now,
        )
        content_hash = compute_content_hash(
            job.title,
            job.company,
            job.location,
            effective_sal,
            effective_desc,
        )
        updated = self.db.update_job_enrichment(
            job_id,
            description_text=effective_desc,
            salary_text=new_sal,
            posted_at=posted_iso,
            min_yoe=min_yoe,
            max_yoe=max_yoe,
            work_mode=work_mode,
            employment_type=emp_type,
            content_hash=content_hash,
            eval_res=eval_res,
        )
        return {
            "status": "ok",
            "message": f"Enriched JD via {chosen.source} ({len(effective_desc)} chars).",
            "source": chosen.source,
            "job": updated or job,
        }

    async def enrich_missing_jobs(self, *, limit: int = 20, min_desc_len: int = 250) -> dict[str, Any]:
        """Backfill full descriptions for top-ranked active snippet-only jobs."""
        job_ids = self.db.get_unenriched_active_job_ids(limit=limit, min_desc_len=min_desc_len)
        blocked_sources: set[str] = set()
        counts = {
            "attempted": 0,
            "enriched": 0,
            "unchanged": 0,
            "blocked": 0,
            "errors": 0,
        }
        for idx, jid in enumerate(job_ids):
            if idx > 0:
                await asyncio.sleep(0.4)
            counts["attempted"] += 1
            res = await self.enrich_job(jid, blocked_sources=blocked_sources)
            if res is None:
                counts["errors"] += 1
                continue
            status = res["status"]
            if status == "ok":
                counts["enriched"] += 1
            elif status == "unchanged":
                counts["unchanged"] += 1
            elif status in ("blocked", "rate_limited", "auth_gated"):
                counts["blocked"] += 1
            else:
                counts["errors"] += 1
        return counts

    def re_evaluate_existing_jobs(self) -> int:
        """Re-run title cleanup, YOE extraction, matcher scoring, agency, noise, and NEW aging."""
        now = datetime.now(UTC)
        today_hk = now.astimezone(HK_TZ).date()
        muted = self.db.get_muted_company_set()
        updated = 0
        with self.db.connect() as conn:
            rows = conn.execute("SELECT * FROM canonical_jobs").fetchall()
            for row in rows:
                title_clean = clean_title_display(str(row["title"]))
                desc_text = str(row["description_text"])
                min_yoe, max_yoe = extract_yoe(title_clean, desc_text)
                if min_yoe is None:
                    min_yoe = row["min_yoe"]
                if max_yoe is None:
                    max_yoe = row["max_yoe"]

                posted_dt = parse_posted_datetime(row["posted_at"], now=now) if row["posted_at"] else None
                eval_res = self.matcher.evaluate(
                    title=title_clean,
                    company=str(row["company"]),
                    location=str(row["location"]),
                    description=desc_text,
                    min_yoe=min_yoe,
                    max_yoe=max_yoe,
                    posted_at=posted_dt,
                    query_track_hint=str(row["primary_track"]),
                    muted_companies=muted,
                    now=now,
                )

                next_diff = str(row["diff_status"])
                if next_diff == "NEW" and not bool(row["is_demo"]):
                    first_dt = parse_posted_datetime(str(row["first_seen_at"]), now=now)
                    if first_dt is not None and first_dt.astimezone(HK_TZ).date() < today_hk:
                        next_diff = "SEEN"

                conn.execute(
                    """
                    UPDATE canonical_jobs
                    SET title = ?,
                        normalized_title = ?,
                        normalized_company = ?,
                        min_yoe = ?,
                        max_yoe = ?,
                        diff_status = ?,
                        primary_track = ?,
                        tracks_json = ?,
                        is_stale = ?,
                        is_noise = ?,
                        noise_reason = ?,
                        is_agency = ?,
                        agency_reason = ?,
                        fit_score = ?,
                        score_breakdown_json = ?,
                        matched_skills_json = ?,
                        missing_skills_json = ?
                    WHERE id = ?
                    """,
                    (
                        title_clean,
                        normalize_title(title_clean),
                        normalize_company(str(row["company"])),
                        min_yoe,
                        max_yoe,
                        next_diff,
                        eval_res["primary_track"],
                        json.dumps(eval_res["tracks"]),
                        1 if eval_res["is_stale"] else 0,
                        1 if eval_res["is_noise"] else 0,
                        eval_res["noise_reason"],
                        1 if eval_res.get("is_agency") else 0,
                        str(eval_res.get("agency_reason") or ""),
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
        send_macos_notification(
            "JobSeek Daily Diff",
            f"{len(new_jobs)} new matching HK jobs ({summary.get('repost', 0)} reposts caught).",
        )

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
