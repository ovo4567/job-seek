"""SQLite persistence layer for JobSeek."""

from __future__ import annotations

import json
import sqlite3
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from jobseek.models import (
    CanonicalJobOut,
    DashboardStatsOut,
    JobSnapshotOut,
    JobSourceLink,
    RunOut,
    ScoreBreakdown,
)

SCHEMA_SQL = """
PRAGMA journal_mode = WAL;
PRAGMA foreign_keys = ON;

CREATE TABLE IF NOT EXISTS fetch_runs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    started_at TEXT NOT NULL,
    completed_at TEXT,
    trigger_type TEXT NOT NULL,
    sources_json TEXT NOT NULL,
    status TEXT NOT NULL,
    summary_json TEXT NOT NULL DEFAULT '{}',
    is_demo INTEGER NOT NULL DEFAULT 0
);

CREATE TABLE IF NOT EXISTS canonical_jobs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    canonical_key TEXT NOT NULL UNIQUE,
    title TEXT NOT NULL,
    normalized_title TEXT NOT NULL,
    company TEXT NOT NULL,
    normalized_company TEXT NOT NULL,
    location TEXT NOT NULL DEFAULT 'Hong Kong',
    primary_track TEXT NOT NULL,
    tracks_json TEXT NOT NULL DEFAULT '[]',
    salary_text TEXT NOT NULL DEFAULT '',
    employment_type TEXT NOT NULL DEFAULT '',
    work_mode TEXT NOT NULL DEFAULT '',
    min_yoe REAL,
    max_yoe REAL,
    posted_at TEXT,
    first_seen_at TEXT NOT NULL,
    last_seen_at TEXT NOT NULL,
    first_run_id INTEGER,
    last_run_id INTEGER,
    diff_status TEXT NOT NULL DEFAULT 'NEW',
    diff_run_id INTEGER,
    repost_count INTEGER NOT NULL DEFAULT 0,
    previous_seen_at TEXT,
    is_active INTEGER NOT NULL DEFAULT 1,
    is_stale INTEGER NOT NULL DEFAULT 0,
    is_noise INTEGER NOT NULL DEFAULT 0,
    noise_reason TEXT NOT NULL DEFAULT '',
    is_agency INTEGER NOT NULL DEFAULT 0,
    agency_reason TEXT NOT NULL DEFAULT '',
    fit_score INTEGER NOT NULL DEFAULT 0,
    score_breakdown_json TEXT NOT NULL DEFAULT '{}',
    matched_skills_json TEXT NOT NULL DEFAULT '[]',
    missing_skills_json TEXT NOT NULL DEFAULT '[]',
    description_text TEXT NOT NULL DEFAULT '',
    previous_description_text TEXT NOT NULL DEFAULT '',
    changed_fields_json TEXT NOT NULL DEFAULT '[]',
    content_hash TEXT NOT NULL,
    triage_status TEXT NOT NULL DEFAULT 'unreviewed',
    application_stage TEXT NOT NULL DEFAULT '',
    applied_at TEXT,
    notes TEXT NOT NULL DEFAULT '',
    cv_variant_used TEXT NOT NULL DEFAULT '',
    referral_status TEXT NOT NULL DEFAULT '',
    referral_contact TEXT NOT NULL DEFAULT '',
    is_demo INTEGER NOT NULL DEFAULT 0
);

CREATE INDEX IF NOT EXISTS idx_canonical_jobs_diff ON canonical_jobs(diff_status, triage_status);
CREATE INDEX IF NOT EXISTS idx_canonical_jobs_company ON canonical_jobs(normalized_company);
CREATE INDEX IF NOT EXISTS idx_canonical_jobs_score ON canonical_jobs(fit_score DESC);

CREATE TABLE IF NOT EXISTS job_sources (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    canonical_job_id INTEGER NOT NULL REFERENCES canonical_jobs(id) ON DELETE CASCADE,
    source TEXT NOT NULL,
    source_job_id TEXT NOT NULL,
    url TEXT NOT NULL,
    title_raw TEXT NOT NULL,
    company_raw TEXT NOT NULL,
    posted_at TEXT,
    first_seen_at TEXT NOT NULL,
    last_seen_at TEXT NOT NULL,
    last_run_id INTEGER,
    is_active INTEGER NOT NULL DEFAULT 1,
    content_hash TEXT NOT NULL,
    UNIQUE(source, source_job_id)
);

CREATE INDEX IF NOT EXISTS idx_job_sources_canonical ON job_sources(canonical_job_id);
CREATE INDEX IF NOT EXISTS idx_job_sources_source ON job_sources(source, is_active);

CREATE TABLE IF NOT EXISTS job_snapshots (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    canonical_job_id INTEGER NOT NULL REFERENCES canonical_jobs(id) ON DELETE CASCADE,
    run_id INTEGER NOT NULL REFERENCES fetch_runs(id) ON DELETE CASCADE,
    source TEXT NOT NULL,
    source_job_id TEXT NOT NULL,
    captured_at TEXT NOT NULL,
    diff_event TEXT NOT NULL,
    title TEXT NOT NULL,
    salary_text TEXT NOT NULL DEFAULT '',
    posted_at TEXT,
    content_hash TEXT NOT NULL,
    description_text TEXT NOT NULL DEFAULT '',
    raw_json TEXT NOT NULL DEFAULT '{}'
);

CREATE INDEX IF NOT EXISTS idx_job_snapshots_canonical ON job_snapshots(canonical_job_id, captured_at DESC);

CREATE TABLE IF NOT EXISTS muted_companies (
    company_normalized TEXT PRIMARY KEY,
    company_display TEXT NOT NULL,
    reason TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL
);
"""


def utc_now_iso() -> str:
    """Return current UTC timestamp in ISO-8601 format."""
    return datetime.now(UTC).isoformat()


def _safe_json_loads(raw: str | None, default: Any) -> Any:
    if not raw:
        return default
    try:
        return json.loads(raw)
    except json.JSONDecodeError:
        return default


class Database:
    """SQLite database repository for JobSeek."""

    def __init__(self, db_path: Path) -> None:
        self.db_path = Path(db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self.init_schema()

    @contextmanager
    def connect(self) -> Iterator[sqlite3.Connection]:
        """Open a transactional SQLite connection with row access."""
        conn = sqlite3.connect(self.db_path, timeout=30.0)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA foreign_keys = ON;")
        try:
            yield conn
            conn.commit()
        except Exception:
            conn.rollback()
            raise
        finally:
            conn.close()

    def init_schema(self) -> None:
        """Create tables and indexes if they do not exist, and migrate missing columns."""
        with self.connect() as conn:
            conn.executescript(SCHEMA_SQL)
            self._migrate_schema(conn)

    @staticmethod
    def _migrate_schema(conn: sqlite3.Connection) -> None:
        cols = {str(r["name"]) for r in conn.execute("PRAGMA table_info(canonical_jobs)").fetchall()}
        if "is_agency" not in cols:
            conn.execute("ALTER TABLE canonical_jobs ADD COLUMN is_agency INTEGER NOT NULL DEFAULT 0")
        if "agency_reason" not in cols:
            conn.execute("ALTER TABLE canonical_jobs ADD COLUMN agency_reason TEXT NOT NULL DEFAULT ''")
        if "cv_variant_used" not in cols:
            conn.execute("ALTER TABLE canonical_jobs ADD COLUMN cv_variant_used TEXT NOT NULL DEFAULT ''")
        if "referral_status" not in cols:
            conn.execute("ALTER TABLE canonical_jobs ADD COLUMN referral_status TEXT NOT NULL DEFAULT ''")
        if "referral_contact" not in cols:
            conn.execute("ALTER TABLE canonical_jobs ADD COLUMN referral_contact TEXT NOT NULL DEFAULT ''")
        conn.execute("CREATE INDEX IF NOT EXISTS idx_canonical_jobs_agency ON canonical_jobs(is_agency)")

    # ------------------------------------------------------------------
    # Fetch Runs
    # ------------------------------------------------------------------
    def create_run(
        self,
        trigger_type: str,
        sources: list[str],
        started_at: str | None = None,
        is_demo: bool = False,
    ) -> int:
        ts = started_at or utc_now_iso()
        with self.connect() as conn:
            cur = conn.execute(
                """
                INSERT INTO fetch_runs (started_at, trigger_type, sources_json, status, is_demo)
                VALUES (?, ?, ?, 'running', ?)
                """,
                (ts, trigger_type, json.dumps(sources), 1 if is_demo else 0),
            )
            return int(cur.lastrowid)

    def finish_run(
        self,
        run_id: int,
        status: str,
        summary: dict[str, Any],
        completed_at: str | None = None,
    ) -> None:
        ts = completed_at or utc_now_iso()
        with self.connect() as conn:
            conn.execute(
                """
                UPDATE fetch_runs
                SET completed_at = ?, status = ?, summary_json = ?
                WHERE id = ?
                """,
                (ts, status, json.dumps(summary), run_id),
            )

    def list_runs(self, limit: int = 20) -> list[RunOut]:
        with self.connect() as conn:
            rows = conn.execute(
                "SELECT * FROM fetch_runs ORDER BY id DESC LIMIT ?",
                (limit,),
            ).fetchall()
        return [self._row_to_run(r) for r in rows]

    def get_latest_run(self) -> RunOut | None:
        runs = self.list_runs(limit=1)
        return runs[0] if runs else None

    # ------------------------------------------------------------------
    # Muted companies
    # ------------------------------------------------------------------
    def list_muted_companies(self) -> list[dict[str, str]]:
        with self.connect() as conn:
            rows = conn.execute(
                "SELECT company_normalized, company_display, reason, created_at "
                "FROM muted_companies ORDER BY created_at DESC"
            ).fetchall()
        return [dict(r) for r in rows]

    def get_muted_company_set(self) -> set[str]:
        with self.connect() as conn:
            rows = conn.execute("SELECT company_normalized FROM muted_companies").fetchall()
        return {str(r["company_normalized"]) for r in rows}

    def get_enriched_source_job_ids(self, source: str, min_desc_len: int = 250) -> set[str]:
        """Return source_job_ids that already have a rich description stored."""
        with self.connect() as conn:
            rows = conn.execute(
                """
                SELECT js.source_job_id
                FROM job_sources js
                JOIN canonical_jobs cj ON cj.id = js.canonical_job_id
                WHERE js.source = ? AND LENGTH(cj.description_text) >= ?
                """,
                (source, min_desc_len),
            ).fetchall()
        return {str(r["source_job_id"]) for r in rows}

    def mute_company(self, company_normalized: str, company_display: str, reason: str = "") -> None:
        now = utc_now_iso()
        with self.connect() as conn:
            conn.execute(
                """
                INSERT INTO muted_companies (company_normalized, company_display, reason, created_at)
                VALUES (?, ?, ?, ?)
                ON CONFLICT(company_normalized) DO UPDATE SET
                    company_display = excluded.company_display,
                    reason = excluded.reason
                """,
                (company_normalized, company_display, reason, now),
            )
            conn.execute(
                """
                UPDATE canonical_jobs
                SET is_noise = 1,
                    noise_reason = CASE
                        WHEN noise_reason = '' THEN 'Muted company'
                        ELSE noise_reason
                    END,
                    triage_status = CASE
                        WHEN triage_status = 'unreviewed' THEN 'hidden'
                        ELSE triage_status
                    END
                WHERE normalized_company = ?
                """,
                (company_normalized,),
            )

    def unmute_company(self, company_normalized: str) -> None:
        with self.connect() as conn:
            conn.execute(
                "DELETE FROM muted_companies WHERE company_normalized = ?",
                (company_normalized,),
            )
            conn.execute(
                """
                UPDATE canonical_jobs
                SET is_noise = 0,
                    noise_reason = '',
                    triage_status = CASE
                        WHEN triage_status = 'hidden' AND noise_reason = 'Muted company' THEN 'unreviewed'
                        ELSE triage_status
                    END
                WHERE normalized_company = ? AND noise_reason = 'Muted company'
                """,
                (company_normalized,),
            )

    # ------------------------------------------------------------------
    # Jobs queries & triage
    # ------------------------------------------------------------------
    def get_dashboard_stats(self) -> DashboardStatsOut:
        with self.connect() as conn:
            row = conn.execute(
                """
                SELECT
                    SUM(CASE WHEN diff_status = 'NEW' AND triage_status = 'unreviewed'
                              AND is_noise = 0 AND is_stale = 0 AND is_active = 1 THEN 1 ELSE 0 END) AS new_today,
                    SUM(CASE WHEN diff_status = 'UPDATED' AND triage_status != 'hidden'
                              AND is_noise = 0 AND is_active = 1 THEN 1 ELSE 0 END) AS updated,
                    SUM(CASE WHEN diff_status = 'REPOST' AND triage_status != 'hidden'
                              AND is_noise = 0 AND is_active = 1 THEN 1 ELSE 0 END) AS reposts,
                    SUM(CASE WHEN triage_status = 'saved' THEN 1 ELSE 0 END) AS saved,
                    SUM(CASE WHEN triage_status = 'applied' THEN 1 ELSE 0 END) AS applied,
                    SUM(CASE WHEN (is_noise = 1 OR is_stale = 1 OR triage_status = 'hidden') THEN 1 ELSE 0 END) AS filtered,
                    SUM(CASE WHEN is_active = 1 AND is_noise = 0 AND is_stale = 0
                              AND triage_status != 'hidden' THEN 1 ELSE 0 END) AS all_active,
                    SUM(CASE WHEN is_active = 0 OR diff_status = 'CLOSED' THEN 1 ELSE 0 END) AS closed,
                    MAX(is_demo) AS has_demo_data
                FROM canonical_jobs
                """
            ).fetchone()

        return DashboardStatsOut(
            new_today=int(row["new_today"] or 0),
            updated=int(row["updated"] or 0),
            reposts=int(row["reposts"] or 0),
            saved=int(row["saved"] or 0),
            applied=int(row["applied"] or 0),
            filtered=int(row["filtered"] or 0),
            all_active=int(row["all_active"] or 0),
            closed=int(row["closed"] or 0),
            last_run=self.get_latest_run(),
            has_demo_data=bool(row["has_demo_data"]),
        )

    def query_jobs(
        self,
        *,
        tab: str = "new",
        track: str | None = None,
        source: str | None = None,
        employer_type: str | None = None,
        search: str | None = None,
        min_score: int | None = None,
        max_yoe: float | None = None,
        max_age_days: int | None = None,
        sort: str = "fit_score",
        limit: int = 200,
    ) -> list[CanonicalJobOut]:
        where_clauses: list[str] = ["1=1"]
        params: list[Any] = []

        if tab == "new":
            where_clauses.append(
                "cj.diff_status = 'NEW' AND cj.triage_status = 'unreviewed' "
                "AND cj.is_noise = 0 AND cj.is_stale = 0 AND cj.is_active = 1"
            )
        elif tab == "updated":
            where_clauses.append(
                "cj.diff_status = 'UPDATED' AND cj.triage_status != 'hidden' "
                "AND cj.is_noise = 0 AND cj.is_active = 1"
            )
        elif tab == "reposts":
            where_clauses.append(
                "cj.diff_status = 'REPOST' AND cj.triage_status != 'hidden' "
                "AND cj.is_noise = 0 AND cj.is_active = 1"
            )
        elif tab == "saved":
            where_clauses.append("cj.triage_status = 'saved'")
        elif tab == "applied":
            where_clauses.append("cj.triage_status = 'applied'")
        elif tab == "filtered":
            where_clauses.append("(cj.is_noise = 1 OR cj.is_stale = 1 OR cj.triage_status = 'hidden')")
        elif tab == "closed":
            where_clauses.append("(cj.is_active = 0 OR cj.diff_status = 'CLOSED')")
        elif tab == "all":
            where_clauses.append(
                "cj.is_active = 1 AND cj.is_noise = 0 AND cj.is_stale = 0 AND cj.triage_status != 'hidden'"
            )

        if track and track.lower() != "all":
            where_clauses.append("(cj.primary_track = ? OR cj.tracks_json LIKE ?)")
            params.extend([track, f'%"{track}"%'])

        if source and source.lower() != "all":
            where_clauses.append(
                "EXISTS (SELECT 1 FROM job_sources js WHERE js.canonical_job_id = cj.id AND js.source = ?)"
            )
            params.append(source.lower())

        if employer_type == "direct":
            where_clauses.append("cj.is_agency = 0")
        elif employer_type == "agency":
            where_clauses.append("cj.is_agency = 1")

        if search and search.strip():
            like_term = f"%{search.strip().lower()}%"
            where_clauses.append(
                "(LOWER(cj.title) LIKE ? OR LOWER(cj.company) LIKE ? OR LOWER(cj.description_text) LIKE ?)"
            )
            params.extend([like_term, like_term, like_term])

        if min_score is not None and min_score > 0:
            where_clauses.append("cj.fit_score >= ?")
            params.append(min_score)

        if max_yoe is not None:
            where_clauses.append("(cj.min_yoe IS NULL OR cj.min_yoe <= ?)")
            params.append(max_yoe)

        if max_age_days is not None and max_age_days > 0:
            where_clauses.append(
                "(cj.posted_at IS NULL OR julianday('now') - julianday(cj.posted_at) <= ?)"
            )
            params.append(max_age_days)

        order_map = {
            "fit_score": "cj.fit_score DESC, cj.first_seen_at DESC",
            "newest": "COALESCE(cj.posted_at, cj.first_seen_at) DESC, cj.fit_score DESC",
            "first_seen": "cj.first_seen_at DESC, cj.fit_score DESC",
        }
        order_sql = order_map.get(sort, order_map["fit_score"])

        sql = f"""
            SELECT cj.*
            FROM canonical_jobs cj
            WHERE {' AND '.join(where_clauses)}
            ORDER BY {order_sql}
            LIMIT ?
        """
        params.append(limit)

        with self.connect() as conn:
            rows = conn.execute(sql, params).fetchall()
            job_ids = [int(r["id"]) for r in rows]
            sources_by_job = self._fetch_sources_map(conn, job_ids)

        return [self._row_to_canonical_job(r, sources_by_job.get(int(r["id"]), [])) for r in rows]

    def get_job(self, job_id: int) -> CanonicalJobOut | None:
        with self.connect() as conn:
            row = conn.execute("SELECT * FROM canonical_jobs WHERE id = ?", (job_id,)).fetchone()
            if row is None:
                return None
            sources_by_job = self._fetch_sources_map(conn, [job_id])
        return self._row_to_canonical_job(row, sources_by_job.get(job_id, []))

    def get_job_snapshots(self, job_id: int) -> list[JobSnapshotOut]:
        with self.connect() as conn:
            rows = conn.execute(
                """
                SELECT id, run_id, source, source_job_id, captured_at, diff_event,
                       title, salary_text, posted_at, description_text
                FROM job_snapshots
                WHERE canonical_job_id = ?
                ORDER BY id DESC
                """,
                (job_id,),
            ).fetchall()
        return [
            JobSnapshotOut(
                id=int(r["id"]),
                run_id=int(r["run_id"]),
                source=str(r["source"]),
                source_job_id=str(r["source_job_id"]),
                captured_at=str(r["captured_at"]),
                diff_event=str(r["diff_event"]),
                title=str(r["title"]),
                salary_text=str(r["salary_text"] or ""),
                posted_at=r["posted_at"],
                description_text=str(r["description_text"] or ""),
            )
            for r in rows
        ]

    def update_job_triage(
        self,
        job_id: int,
        *,
        triage_status: str | None = None,
        application_stage: str | None = None,
        notes: str | None = None,
        is_noise: bool | None = None,
        cv_variant_used: str | None = None,
        referral_status: str | None = None,
        referral_contact: str | None = None,
    ) -> CanonicalJobOut | None:
        updates: list[str] = []
        params: list[Any] = []

        if triage_status is not None:
            updates.append("triage_status = ?")
            params.append(triage_status)
            if triage_status == "applied":
                updates.append("applied_at = COALESCE(applied_at, ?)")
                params.append(utc_now_iso())
                if application_stage is None:
                    updates.append(
                        "application_stage = CASE WHEN application_stage = '' THEN 'applied' ELSE application_stage END"
                    )
            if triage_status != "hidden" and is_noise is None:
                # Explicitly restoring/saving/applying overrides soft noise flag if user un-hides
                pass

        if application_stage is not None:
            updates.append("application_stage = ?")
            params.append(application_stage)

        if notes is not None:
            updates.append("notes = ?")
            params.append(notes)

        if cv_variant_used is not None:
            updates.append("cv_variant_used = ?")
            params.append(cv_variant_used)

        if referral_status is not None:
            updates.append("referral_status = ?")
            params.append(referral_status)

        if referral_contact is not None:
            updates.append("referral_contact = ?")
            params.append(referral_contact)

        if is_noise is not None:
            updates.append("is_noise = ?")
            params.append(1 if is_noise else 0)
            if not is_noise:
                updates.append("noise_reason = ''")

        if not updates:
            return self.get_job(job_id)

        params.append(job_id)
        with self.connect() as conn:
            conn.execute(
                f"UPDATE canonical_jobs SET {', '.join(updates)} WHERE id = ?",
                params,
            )
        return self.get_job(job_id)

    def get_unenriched_active_job_ids(self, *, limit: int = 20, min_desc_len: int = 250) -> list[int]:
        """Return IDs of active non-noise, non-demo jobs still missing full descriptions."""
        with self.connect() as conn:
            rows = conn.execute(
                """
                SELECT id
                FROM canonical_jobs
                WHERE is_active = 1
                  AND is_noise = 0
                  AND is_stale = 0
                  AND is_demo = 0
                  AND triage_status != 'hidden'
                  AND LENGTH(description_text) < ?
                ORDER BY fit_score DESC, first_seen_at DESC
                LIMIT ?
                """,
                (min_desc_len, limit),
            ).fetchall()
        return [int(r["id"]) for r in rows]

    def update_job_enrichment(
        self,
        job_id: int,
        *,
        description_text: str,
        salary_text: str,
        posted_at: str | None,
        min_yoe: float | None,
        max_yoe: float | None,
        work_mode: str,
        employment_type: str,
        content_hash: str,
        eval_res: dict[str, Any],
    ) -> CanonicalJobOut | None:
        """Persist enriched JD details and refreshed matcher evaluation for a job."""
        with self.connect() as conn:
            conn.execute(
                """
                UPDATE canonical_jobs
                SET description_text = ?,
                    salary_text = COALESCE(NULLIF(?, ''), salary_text),
                    posted_at = COALESCE(?, posted_at),
                    min_yoe = COALESCE(?, min_yoe),
                    max_yoe = COALESCE(?, max_yoe),
                    work_mode = COALESCE(NULLIF(?, ''), work_mode),
                    employment_type = COALESCE(NULLIF(?, ''), employment_type),
                    content_hash = ?,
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
                    description_text,
                    salary_text,
                    posted_at,
                    min_yoe,
                    max_yoe,
                    work_mode,
                    employment_type,
                    content_hash,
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
                    job_id,
                ),
            )
        return self.get_job(job_id)

    def mark_all_new_seen(self) -> int:
        """Promote unreviewed NEW jobs to SEEN/unreviewed or leave triage intact."""
        with self.connect() as conn:
            cur = conn.execute(
                """
                UPDATE canonical_jobs
                SET diff_status = 'SEEN'
                WHERE diff_status = 'NEW' AND triage_status = 'unreviewed'
                  AND is_noise = 0 AND is_stale = 0
                """
            )
            return int(cur.rowcount)

    def clear_demo_data(self) -> dict[str, int]:
        """Remove all demo-flagged jobs and runs without touching real data."""
        with self.connect() as conn:
            jobs_cur = conn.execute("DELETE FROM canonical_jobs WHERE is_demo = 1")
            runs_cur = conn.execute("DELETE FROM fetch_runs WHERE is_demo = 1")
        return {
            "deleted_jobs": int(jobs_cur.rowcount),
            "deleted_runs": int(runs_cur.rowcount),
        }

    # ------------------------------------------------------------------
    # Internal row mapping helpers
    # ------------------------------------------------------------------
    def _fetch_sources_map(
        self, conn: sqlite3.Connection, job_ids: list[int]
    ) -> dict[int, list[JobSourceLink]]:
        if not job_ids:
            return {}
        placeholders = ",".join("?" for _ in job_ids)
        rows = conn.execute(
            f"""
            SELECT * FROM job_sources
            WHERE canonical_job_id IN ({placeholders})
            ORDER BY first_seen_at ASC
            """,
            job_ids,
        ).fetchall()
        result: dict[int, list[JobSourceLink]] = {}
        for r in rows:
            cid = int(r["canonical_job_id"])
            result.setdefault(cid, []).append(
                JobSourceLink(
                    source=str(r["source"]),
                    source_job_id=str(r["source_job_id"]),
                    url=str(r["url"]),
                    title_raw=str(r["title_raw"]),
                    company_raw=str(r["company_raw"]),
                    posted_at=r["posted_at"],
                    first_seen_at=str(r["first_seen_at"]),
                    last_seen_at=str(r["last_seen_at"]),
                    is_active=bool(r["is_active"]),
                )
            )
        return result

    def _row_to_run(self, row: sqlite3.Row) -> RunOut:
        return RunOut(
            id=int(row["id"]),
            started_at=str(row["started_at"]),
            completed_at=row["completed_at"],
            trigger_type=str(row["trigger_type"]),
            sources=_safe_json_loads(row["sources_json"], []),
            status=str(row["status"]),
            summary=_safe_json_loads(row["summary_json"], {}),
            is_demo=bool(row["is_demo"]),
        )

    def _row_to_canonical_job(
        self, row: sqlite3.Row, sources: list[JobSourceLink]
    ) -> CanonicalJobOut:
        breakdown_raw = _safe_json_loads(row["score_breakdown_json"], {})
        breakdown = ScoreBreakdown.model_validate(breakdown_raw) if breakdown_raw else ScoreBreakdown()
        return CanonicalJobOut(
            id=int(row["id"]),
            canonical_key=str(row["canonical_key"]),
            title=str(row["title"]),
            normalized_title=str(row["normalized_title"]),
            company=str(row["company"]),
            normalized_company=str(row["normalized_company"]),
            location=str(row["location"]),
            primary_track=str(row["primary_track"]),
            tracks=_safe_json_loads(row["tracks_json"], []),
            salary_text=str(row["salary_text"] or ""),
            employment_type=str(row["employment_type"] or ""),
            work_mode=str(row["work_mode"] or ""),
            min_yoe=row["min_yoe"],
            max_yoe=row["max_yoe"],
            posted_at=row["posted_at"],
            first_seen_at=str(row["first_seen_at"]),
            last_seen_at=str(row["last_seen_at"]),
            diff_status=str(row["diff_status"]),
            repost_count=int(row["repost_count"] or 0),
            previous_seen_at=row["previous_seen_at"],
            is_active=bool(row["is_active"]),
            is_stale=bool(row["is_stale"]),
            is_noise=bool(row["is_noise"]),
            noise_reason=str(row["noise_reason"] or ""),
            is_agency=bool(row["is_agency"]),
            agency_reason=str(row["agency_reason"] or ""),
            fit_score=int(row["fit_score"] or 0),
            score_breakdown=breakdown,
            matched_skills=_safe_json_loads(row["matched_skills_json"], []),
            missing_skills=_safe_json_loads(row["missing_skills_json"], []),
            description_text=str(row["description_text"] or ""),
            previous_description_text=str(row["previous_description_text"] or ""),
            changed_fields=_safe_json_loads(row["changed_fields_json"], []),
            triage_status=str(row["triage_status"]),
            application_stage=str(row["application_stage"] or ""),
            applied_at=row["applied_at"],
            notes=str(row["notes"] or ""),
            cv_variant_used=str(row["cv_variant_used"] or ""),
            referral_status=str(row["referral_status"] or ""),
            referral_contact=str(row["referral_contact"] or ""),
            is_demo=bool(row["is_demo"]),
            sources=sources,
        )
