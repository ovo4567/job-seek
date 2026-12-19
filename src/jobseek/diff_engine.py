"""Snapshot diff engine, cross-platform deduplication, and repost detection."""

from __future__ import annotations

import json
import sqlite3
from datetime import UTC, datetime, timedelta
from typing import Any, Protocol

from jobseek.config import ProfileConfig
from jobseek.db import Database
from jobseek.models import (
    DiffStatus,
    RawJobPosting,
    ScoreBreakdown,
    SourceFetchReport,
)
from jobseek.normalize import (
    HK_TZ,
    build_canonical_key,
    clean_title_display,
    compute_content_hash,
    detect_employment_type,
    detect_work_mode,
    extract_yoe,
    html_to_clean_text,
    normalize_company,
    normalize_title,
    parse_posted_datetime,
    text_similarity,
)


class JobEvaluator(Protocol):
    """Protocol implemented by JobMatcher for scoring and noise classification."""

    def evaluate(
        self,
        *,
        title: str,
        company: str,
        location: str,
        description: str,
        min_yoe: float | None,
        max_yoe: float | None,
        posted_at: datetime | None,
        query_track_hint: str,
        muted_companies: set[str],
        now: datetime,
    ) -> dict[str, Any]:
        """Return track, score, skills, and noise/stale flags."""


class DefaultPassThroughEvaluator:
    """Fallback evaluator when DiffEngine is used without a full JobMatcher."""

    def __init__(self, profile: ProfileConfig) -> None:
        self.profile = profile

    def evaluate(
        self,
        *,
        title: str,
        company: str,
        location: str,
        description: str,
        min_yoe: float | None,
        max_yoe: float | None,
        posted_at: datetime | None,
        query_track_hint: str,
        muted_companies: set[str],
        now: datetime,
    ) -> dict[str, Any]:
        is_stale = False
        if posted_at is not None:
            age_days = (now - posted_at).total_seconds() / 86400.0
            is_stale = age_days > self.profile.search.max_age_days
        norm_comp = normalize_company(company)
        is_noise = norm_comp in muted_companies
        noise_reason = "Muted company" if is_noise else ""
        return {
            "primary_track": query_track_hint or "Data",
            "tracks": [query_track_hint] if query_track_hint else ["Data"],
            "fit_score": 50,
            "score_breakdown": ScoreBreakdown(total=50),
            "matched_skills": [],
            "missing_skills": [],
            "is_noise": is_noise,
            "noise_reason": noise_reason,
            "is_stale": is_stale,
            "is_agency": False,
            "agency_reason": "",
        }


class DiffEngine:
    """Ingests raw job postings, deduplicates across sources, and computes snapshot diffs."""

    def __init__(
        self,
        db: Database,
        profile: ProfileConfig,
        evaluator: JobEvaluator | None = None,
    ) -> None:
        self.db = db
        self.profile = profile
        self.evaluator = evaluator or DefaultPassThroughEvaluator(profile)

    def ingest_batch(
        self,
        postings: list[RawJobPosting],
        *,
        run_id: int,
        now: datetime | None = None,
        is_demo: bool = False,
        source_reports: dict[str, SourceFetchReport] | None = None,
    ) -> dict[str, SourceFetchReport]:
        """Process a batch of raw postings within an active fetch_run."""
        ts_now = now or datetime.now(UTC)
        now_iso = ts_now.isoformat()
        reports = source_reports or {}
        muted = self.db.get_muted_company_set()

        with self.db.connect() as conn:
            self._age_out_prior_day_new_jobs(conn, ts_now=ts_now, is_demo=is_demo)
            for raw in postings:
                report = reports.setdefault(raw.source, SourceFetchReport(source=raw.source))
                report.fetched_count += 1
                event, is_noise, is_stale = self._ingest_single(
                    conn=conn,
                    raw=raw,
                    run_id=run_id,
                    ts_now=ts_now,
                    now_iso=now_iso,
                    muted=muted,
                    is_demo=is_demo,
                )
                if event == DiffStatus.NEW.value:
                    report.new_count += 1
                elif event == DiffStatus.UPDATED.value:
                    report.updated_count += 1
                elif event == DiffStatus.REPOST.value:
                    report.repost_count += 1
                else:
                    report.seen_count += 1

                if is_noise:
                    report.filtered_noise_count += 1
                if is_stale:
                    report.filtered_stale_count += 1

        return reports

    @staticmethod
    def _age_out_prior_day_new_jobs(
        conn: sqlite3.Connection,
        *,
        ts_now: datetime,
        is_demo: bool,
    ) -> int:
        """Transition un-reseen NEW jobs from earlier HK calendar days to SEEN."""
        today_hk = ts_now.astimezone(HK_TZ).date()
        rows = conn.execute(
            """
            SELECT id, first_seen_at
            FROM canonical_jobs
            WHERE diff_status = 'NEW' AND is_demo = ?
            """,
            (1 if is_demo else 0,),
        ).fetchall()
        aged_ids: list[int] = []
        for row in rows:
            first_dt = parse_posted_datetime(str(row["first_seen_at"]), now=ts_now)
            if first_dt is not None and first_dt.astimezone(HK_TZ).date() < today_hk:
                aged_ids.append(int(row["id"]))
        if not aged_ids:
            return 0
        placeholders = ",".join("?" for _ in aged_ids)
        conn.execute(
            f"UPDATE canonical_jobs SET diff_status = 'SEEN' WHERE id IN ({placeholders})",
            aged_ids,
        )
        return len(aged_ids)

    def reconcile_closed_jobs(
        self,
        *,
        source: str,
        seen_source_job_ids: set[str],
        run_id: int,
        grace_days: int = 3,
        now: datetime | None = None,
    ) -> int:
        """Mark active listings on a cleanly swept source as closed if absent past grace window."""
        ts_now = now or datetime.now(UTC)
        cutoff_iso = (ts_now - timedelta(days=grace_days)).isoformat()
        closed_count = 0

        with self.db.connect() as conn:
            rows = conn.execute(
                """
                SELECT js.id AS js_id, js.canonical_job_id, js.source_job_id, js.last_seen_at
                FROM job_sources js
                JOIN canonical_jobs cj ON cj.id = js.canonical_job_id
                WHERE js.source = ?
                  AND js.is_active = 1
                  AND cj.triage_status NOT IN ('saved', 'applied')
                """,
                (source,),
            ).fetchall()

            for r in rows:
                sid = str(r["source_job_id"])
                if sid in seen_source_job_ids:
                    continue
                if str(r["last_seen_at"]) > cutoff_iso:
                    continue
                conn.execute(
                    "UPDATE job_sources SET is_active = 0 WHERE id = ?",
                    (int(r["js_id"]),),
                )
                active_other = conn.execute(
                    "SELECT COUNT(*) AS cnt FROM job_sources WHERE canonical_job_id = ? AND is_active = 1",
                    (int(r["canonical_job_id"]),),
                ).fetchone()
                if int(active_other["cnt"]) == 0:
                    conn.execute(
                        """
                        UPDATE canonical_jobs
                        SET is_active = 0, diff_status = 'CLOSED', diff_run_id = ?
                        WHERE id = ?
                        """,
                        (run_id, int(r["canonical_job_id"])),
                    )
                    closed_count += 1
        return closed_count

    def _ingest_single(
        self,
        *,
        conn: sqlite3.Connection,
        raw: RawJobPosting,
        run_id: int,
        ts_now: datetime,
        now_iso: str,
        muted: set[str],
        is_demo: bool,
    ) -> tuple[str, bool, bool]:
        desc_clean = html_to_clean_text(raw.description)
        title_clean = clean_title_display(raw.title)
        company_clean = " ".join(raw.company.split()).strip() or "Unknown Company"
        location_clean = " ".join((raw.location or "Hong Kong").split()).strip()
        salary_clean = " ".join((raw.salary_text or "").split()).strip()

        norm_title = normalize_title(title_clean)
        norm_company = normalize_company(company_clean)
        canonical_key = build_canonical_key(norm_company, norm_title)

        posted_dt = raw.posted_at or parse_posted_datetime(raw.posted_label, now=ts_now)
        posted_iso = posted_dt.isoformat() if posted_dt else None

        min_yoe, max_yoe = extract_yoe(title_clean, desc_clean)
        work_mode = raw.work_mode or detect_work_mode(f"{title_clean}\n{desc_clean}")
        emp_type = detect_employment_type(title_clean, desc_clean, raw.employment_type)

        eval_res = self.evaluator.evaluate(
            title=title_clean,
            company=company_clean,
            location=location_clean,
            description=desc_clean,
            min_yoe=min_yoe,
            max_yoe=max_yoe,
            posted_at=posted_dt,
            query_track_hint=raw.query_track_hint,
            muted_companies=muted,
            now=ts_now,
        )

        content_hash = compute_content_hash(
            title_clean,
            company_clean,
            location_clean,
            salary_clean,
            desc_clean,
        )

        # 1. Exact source_key match
        existing_source = conn.execute(
            """
            SELECT js.*, cj.id AS cj_id, cj.title AS cj_title, cj.salary_text AS cj_salary,
                   cj.description_text AS cj_desc, cj.content_hash AS cj_hash,
                   cj.first_seen_at AS cj_first_seen, cj.diff_status AS cj_diff_status,
                   cj.triage_status AS cj_triage
            FROM job_sources js
            JOIN canonical_jobs cj ON cj.id = js.canonical_job_id
            WHERE js.source = ? AND js.source_job_id = ?
            """,
            (raw.source, raw.source_job_id),
        ).fetchone()

        if existing_source is not None:
            return self._handle_existing_source(
                conn=conn,
                existing=existing_source,
                raw=raw,
                run_id=run_id,
                ts_now=ts_now,
                now_iso=now_iso,
                title_clean=title_clean,
                salary_clean=salary_clean,
                desc_clean=desc_clean,
                posted_iso=posted_iso,
                min_yoe=min_yoe,
                max_yoe=max_yoe,
                work_mode=work_mode,
                emp_type=emp_type,
                content_hash=content_hash,
                eval_res=eval_res,
            )

        # 2. Match existing canonical job across platforms or via repost
        matched_canonical = self._find_matching_canonical(
            conn=conn,
            canonical_key=canonical_key,
            norm_company=norm_company,
            norm_title=norm_title,
            desc_clean=desc_clean,
        )

        if matched_canonical is not None:
            return self._handle_canonical_match(
                conn=conn,
                matched=matched_canonical,
                raw=raw,
                run_id=run_id,
                ts_now=ts_now,
                now_iso=now_iso,
                title_clean=title_clean,
                company_clean=company_clean,
                salary_clean=salary_clean,
                desc_clean=desc_clean,
                posted_iso=posted_iso,
                min_yoe=min_yoe,
                max_yoe=max_yoe,
                work_mode=work_mode,
                emp_type=emp_type,
                content_hash=content_hash,
                eval_res=eval_res,
            )

        # 3. Brand new canonical job
        unique_key = self._ensure_unique_canonical_key(conn, canonical_key, raw.source, raw.source_job_id)
        cur = conn.execute(
            """
            INSERT INTO canonical_jobs (
                canonical_key, title, normalized_title, company, normalized_company,
                location, primary_track, tracks_json, salary_text, employment_type,
                work_mode, min_yoe, max_yoe, posted_at, first_seen_at, last_seen_at,
                first_run_id, last_run_id, diff_status, diff_run_id,
                is_active, is_stale, is_noise, noise_reason, is_agency, agency_reason, fit_score,
                score_breakdown_json, matched_skills_json, missing_skills_json,
                description_text, content_hash, is_demo
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'NEW', ?, 1, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                unique_key,
                title_clean,
                norm_title,
                company_clean,
                norm_company,
                location_clean,
                eval_res["primary_track"],
                json.dumps(eval_res["tracks"]),
                salary_clean,
                emp_type,
                work_mode,
                min_yoe,
                max_yoe,
                posted_iso,
                now_iso,
                now_iso,
                run_id,
                run_id,
                run_id,
                1 if eval_res["is_stale"] else 0,
                1 if eval_res["is_noise"] else 0,
                eval_res["noise_reason"],
                1 if eval_res.get("is_agency") else 0,
                str(eval_res.get("agency_reason") or ""),
                eval_res["fit_score"],
                json.dumps(eval_res["score_breakdown"].model_dump()),
                json.dumps(eval_res["matched_skills"]),
                json.dumps(eval_res["missing_skills"]),
                desc_clean,
                content_hash,
                1 if is_demo else 0,
            ),
        )
        canonical_id = int(cur.lastrowid)

        conn.execute(
            """
            INSERT INTO job_sources (
                canonical_job_id, source, source_job_id, url, title_raw, company_raw,
                posted_at, first_seen_at, last_seen_at, last_run_id, is_active, content_hash
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 1, ?)
            """,
            (
                canonical_id,
                raw.source,
                raw.source_job_id,
                raw.url,
                title_clean,
                company_clean,
                posted_iso,
                now_iso,
                now_iso,
                run_id,
                content_hash,
            ),
        )
        self._insert_snapshot(
            conn=conn,
            canonical_id=canonical_id,
            run_id=run_id,
            raw=raw,
            now_iso=now_iso,
            diff_event=DiffStatus.NEW.value,
            title=title_clean,
            salary_text=salary_clean,
            posted_iso=posted_iso,
            content_hash=content_hash,
            description_text=desc_clean,
        )
        return DiffStatus.NEW.value, bool(eval_res["is_noise"]), bool(eval_res["is_stale"])

    def _handle_existing_source(
        self,
        *,
        conn: sqlite3.Connection,
        existing: sqlite3.Row,
        raw: RawJobPosting,
        run_id: int,
        ts_now: datetime,
        now_iso: str,
        title_clean: str,
        salary_clean: str,
        desc_clean: str,
        posted_iso: str | None,
        min_yoe: float | None,
        max_yoe: float | None,
        work_mode: str,
        emp_type: str,
        content_hash: str,
        eval_res: dict[str, Any],
    ) -> tuple[str, bool, bool]:
        cid = int(existing["cj_id"])
        js_id = int(existing["id"])
        old_hash = str(existing["content_hash"])
        # Preserve richer description if incoming scrape only returned a short card snippet
        existing_desc = str(existing["cj_desc"] or "")
        effective_desc = desc_clean
        if len(existing_desc) > 250 and len(desc_clean) < len(existing_desc) * 0.45:
            effective_desc = existing_desc
            content_hash = str(existing["cj_hash"])

        changed_fields: list[str] = []
        if content_hash != old_hash:
            if title_clean != str(existing["cj_title"]):
                changed_fields.append("title")
            if salary_clean != str(existing["cj_salary"] or "") and (salary_clean or existing["cj_salary"]):
                changed_fields.append("salary")
            if effective_desc != existing_desc and text_similarity(effective_desc, existing_desc) < 0.985:
                changed_fields.append("description")

        if changed_fields:
            diff_event = DiffStatus.UPDATED.value
            conn.execute(
                """
                UPDATE canonical_jobs
                SET title = ?, salary_text = ?, employment_type = COALESCE(NULLIF(?, ''), employment_type),
                    work_mode = COALESCE(NULLIF(?, ''), work_mode),
                    min_yoe = COALESCE(?, min_yoe), max_yoe = COALESCE(?, max_yoe),
                    posted_at = COALESCE(?, posted_at), last_seen_at = ?, last_run_id = ?,
                    diff_status = 'UPDATED', diff_run_id = ?, is_active = 1,
                    is_stale = ?, is_agency = ?, agency_reason = ?, fit_score = ?, score_breakdown_json = ?,
                    matched_skills_json = ?, missing_skills_json = ?,
                    previous_description_text = description_text,
                    description_text = ?, changed_fields_json = ?, content_hash = ?
                WHERE id = ?
                """,
                (
                    title_clean,
                    salary_clean,
                    emp_type,
                    work_mode,
                    min_yoe,
                    max_yoe,
                    posted_iso,
                    now_iso,
                    run_id,
                    run_id,
                    1 if eval_res["is_stale"] else 0,
                    1 if eval_res.get("is_agency") else 0,
                    str(eval_res.get("agency_reason") or ""),
                    eval_res["fit_score"],
                    json.dumps(eval_res["score_breakdown"].model_dump()),
                    json.dumps(eval_res["matched_skills"]),
                    json.dumps(eval_res["missing_skills"]),
                    effective_desc,
                    json.dumps(changed_fields),
                    content_hash,
                    cid,
                ),
            )
            self._insert_snapshot(
                conn=conn,
                canonical_id=cid,
                run_id=run_id,
                raw=raw,
                now_iso=now_iso,
                diff_event=diff_event,
                title=title_clean,
                salary_text=salary_clean,
                posted_iso=posted_iso,
                content_hash=content_hash,
                description_text=effective_desc,
            )
        else:
            # Determine if this was discovered on an earlier day; if so, transition NEW -> SEEN
            first_seen_dt = parse_posted_datetime(str(existing["cj_first_seen"]), now=ts_now) or ts_now
            same_hk_day = first_seen_dt.astimezone(HK_TZ).date() == ts_now.astimezone(HK_TZ).date()
            current_diff = str(existing["cj_diff_status"])
            if current_diff == DiffStatus.NEW.value and same_hk_day:
                next_diff = DiffStatus.NEW.value
            elif current_diff in (DiffStatus.UPDATED.value, DiffStatus.REPOST.value) and same_hk_day:
                next_diff = current_diff
            else:
                next_diff = DiffStatus.SEEN.value

            diff_event = next_diff
            conn.execute(
                """
                UPDATE canonical_jobs
                SET last_seen_at = ?, last_run_id = ?, diff_status = ?,
                    is_active = 1, is_stale = ?,
                    is_agency = ?, agency_reason = ?,
                    posted_at = COALESCE(?, posted_at)
                WHERE id = ?
                """,
                (
                    now_iso,
                    run_id,
                    next_diff,
                    1 if eval_res["is_stale"] else 0,
                    1 if eval_res.get("is_agency") else 0,
                    str(eval_res.get("agency_reason") or ""),
                    posted_iso,
                    cid,
                ),
            )

        conn.execute(
            """
            UPDATE job_sources
            SET url = ?, last_seen_at = ?, last_run_id = ?, is_active = 1,
                posted_at = COALESCE(?, posted_at), content_hash = ?
            WHERE id = ?
            """,
            (raw.url, now_iso, run_id, posted_iso, content_hash, js_id),
        )
        return diff_event, bool(eval_res["is_noise"]), bool(eval_res["is_stale"])

    def _handle_canonical_match(
        self,
        *,
        conn: sqlite3.Connection,
        matched: sqlite3.Row,
        raw: RawJobPosting,
        run_id: int,
        ts_now: datetime,
        now_iso: str,
        title_clean: str,
        company_clean: str,
        salary_clean: str,
        desc_clean: str,
        posted_iso: str | None,
        min_yoe: float | None,
        max_yoe: float | None,
        work_mode: str,
        emp_type: str,
        content_hash: str,
        eval_res: dict[str, Any],
    ) -> tuple[str, bool, bool]:
        cid = int(matched["id"])
        same_source_rows = conn.execute(
            "SELECT id, source_job_id, last_seen_at FROM job_sources WHERE canonical_job_id = ? AND source = ?",
            (cid, raw.source),
        ).fetchall()

        last_seen_dt = parse_posted_datetime(str(matched["last_seen_at"]), now=ts_now) or ts_now
        gap_hours = (ts_now - last_seen_dt).total_seconds() / 3600.0
        was_inactive = not bool(matched["is_active"])

        old_posted_dt = parse_posted_datetime(matched["posted_at"], now=ts_now) if matched["posted_at"] else None
        new_posted_dt = parse_posted_datetime(posted_iso, now=ts_now) if posted_iso else None
        posted_jump_hours = (
            (new_posted_dt - old_posted_dt).total_seconds() / 3600.0
            if (old_posted_dt and new_posted_dt)
            else 0.0
        )

        # Same source with a brand new source_job_id, reappearing after >= 48h / closed,
        # or refreshed with a posted date >= 72h newer than the original posting -> REPOST
        is_repost = bool(same_source_rows) or was_inactive or gap_hours >= 48.0 or posted_jump_hours >= 72.0

        if is_repost:
            # Deactivate older listing IDs on the same source that got refreshed
            for old_row in same_source_rows:
                conn.execute("UPDATE job_sources SET is_active = 0 WHERE id = ?", (int(old_row["id"]),))

            prev_desc = str(matched["description_text"] or "")
            effective_desc = desc_clean if len(desc_clean) >= len(prev_desc) * 0.6 else prev_desc
            diff_event = DiffStatus.REPOST.value
            conn.execute(
                """
                UPDATE canonical_jobs
                SET last_seen_at = ?, last_run_id = ?, diff_status = 'REPOST', diff_run_id = ?,
                    repost_count = repost_count + 1, previous_seen_at = ?,
                    is_active = 1, is_stale = ?, is_agency = ?, agency_reason = ?,
                    posted_at = COALESCE(?, posted_at),
                    salary_text = COALESCE(NULLIF(?, ''), salary_text),
                    work_mode = COALESCE(NULLIF(?, ''), work_mode),
                    employment_type = COALESCE(NULLIF(?, ''), employment_type),
                    min_yoe = COALESCE(?, min_yoe), max_yoe = COALESCE(?, max_yoe),
                    previous_description_text = description_text,
                    description_text = ?, content_hash = ?
                WHERE id = ?
                """,
                (
                    now_iso,
                    run_id,
                    run_id,
                    str(matched["last_seen_at"]),
                    1 if eval_res["is_stale"] else 0,
                    1 if eval_res.get("is_agency") else 0,
                    str(eval_res.get("agency_reason") or ""),
                    posted_iso,
                    salary_clean,
                    work_mode,
                    emp_type,
                    min_yoe,
                    max_yoe,
                    effective_desc,
                    content_hash,
                    cid,
                ),
            )
        else:
            # Cross-platform duplicate discovered within active window
            diff_event = DiffStatus.SEEN.value
            existing_desc = str(matched["description_text"] or "")
            better_desc = desc_clean if len(desc_clean) > len(existing_desc) + 80 else existing_desc
            conn.execute(
                """
                UPDATE canonical_jobs
                SET last_seen_at = ?, last_run_id = ?,
                    salary_text = COALESCE(NULLIF(salary_text, ''), ?),
                    description_text = ?,
                    fit_score = MAX(fit_score, ?),
                    is_agency = CASE WHEN ? = 1 THEN 1 ELSE is_agency END,
                    agency_reason = CASE WHEN ? = 1 AND agency_reason = '' THEN ? ELSE agency_reason END
                WHERE id = ?
                """,
                (
                    now_iso,
                    run_id,
                    salary_clean,
                    better_desc,
                    eval_res["fit_score"],
                    1 if eval_res.get("is_agency") else 0,
                    1 if eval_res.get("is_agency") else 0,
                    str(eval_res.get("agency_reason") or ""),
                    cid,
                ),
            )

        conn.execute(
            """
            INSERT INTO job_sources (
                canonical_job_id, source, source_job_id, url, title_raw, company_raw,
                posted_at, first_seen_at, last_seen_at, last_run_id, is_active, content_hash
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 1, ?)
            """,
            (
                cid,
                raw.source,
                raw.source_job_id,
                raw.url,
                title_clean,
                company_clean,
                posted_iso,
                now_iso,
                now_iso,
                run_id,
                content_hash,
            ),
        )
        self._insert_snapshot(
            conn=conn,
            canonical_id=cid,
            run_id=run_id,
            raw=raw,
            now_iso=now_iso,
            diff_event=diff_event,
            title=title_clean,
            salary_text=salary_clean,
            posted_iso=posted_iso,
            content_hash=content_hash,
            description_text=desc_clean,
        )
        return diff_event, bool(matched["is_noise"]), bool(eval_res["is_stale"])

    def _find_matching_canonical(
        self,
        *,
        conn: sqlite3.Connection,
        canonical_key: str,
        norm_company: str,
        norm_title: str,
        desc_clean: str,
    ) -> sqlite3.Row | None:
        # Exact normalized company + title match
        exact = conn.execute(
            "SELECT * FROM canonical_jobs WHERE canonical_key = ?",
            (canonical_key,),
        ).fetchone()
        if exact is not None:
            return exact

        # Fuzzy title + JD similarity within same normalized company
        if not norm_company:
            return None
        candidates = conn.execute(
            "SELECT * FROM canonical_jobs WHERE normalized_company = ? ORDER BY last_seen_at DESC LIMIT 30",
            (norm_company,),
        ).fetchall()

        for cand in candidates:
            title_sim = text_similarity(norm_title, str(cand["normalized_title"]))
            if title_sim >= 0.86:
                return cand
            if title_sim >= 0.68 and desc_clean and cand["description_text"]:
                desc_sim = text_similarity(desc_clean, str(cand["description_text"]))
                if desc_sim >= 0.78:
                    return cand

        return None

    def _ensure_unique_canonical_key(
        self,
        conn: sqlite3.Connection,
        base_key: str,
        source: str,
        source_job_id: str,
    ) -> str:
        row = conn.execute(
            "SELECT 1 FROM canonical_jobs WHERE canonical_key = ?",
            (base_key,),
        ).fetchone()
        if row is None:
            return base_key
        return f"{base_key}::{source}:{source_job_id}"

    def _insert_snapshot(
        self,
        *,
        conn: sqlite3.Connection,
        canonical_id: int,
        run_id: int,
        raw: RawJobPosting,
        now_iso: str,
        diff_event: str,
        title: str,
        salary_text: str,
        posted_iso: str | None,
        content_hash: str,
        description_text: str,
    ) -> None:
        conn.execute(
            """
            INSERT INTO job_snapshots (
                canonical_job_id, run_id, source, source_job_id, captured_at,
                diff_event, title, salary_text, posted_at, content_hash,
                description_text, raw_json
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                canonical_id,
                run_id,
                raw.source,
                raw.source_job_id,
                now_iso,
                diff_event,
                title,
                salary_text,
                posted_iso,
                content_hash,
                description_text,
                json.dumps(raw.raw_payload, default=str),
            ),
        )


def compute_line_diff(old_text: str, new_text: str) -> list[dict[str, str]]:
    """Compute a clean line-level diff structure for UI rendering."""
    import difflib

    old_lines = (old_text or "").splitlines()
    new_lines = (new_text or "").splitlines()
    matcher = difflib.SequenceMatcher(None, old_lines, new_lines)
    chunks: list[dict[str, str]] = []
    for tag, i1, i2, j1, j2 in matcher.get_opcodes():
        if tag == "equal":
            for line in new_lines[j1:j2]:
                chunks.append({"type": "context", "text": line})
        elif tag in ("replace", "delete"):
            for line in old_lines[i1:i2]:
                chunks.append({"type": "removed", "text": line})
            if tag == "replace":
                for line in new_lines[j1:j2]:
                    chunks.append({"type": "added", "text": line})
        elif tag == "insert":
            for line in new_lines[j1:j2]:
                chunks.append({"type": "added", "text": line})
    return chunks
