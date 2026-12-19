"""Tests for snapshot diffing, cross-platform dedupe, repost detection, and closing."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from pathlib import Path

from jobseek.config import default_project_root, load_profile
from jobseek.db import Database
from jobseek.diff_engine import DiffEngine, compute_line_diff
from jobseek.matcher import JobMatcher
from jobseek.models import DiffStatus, RawJobPosting


def _setup(tmp_path: Path) -> tuple[Database, DiffEngine]:
    db = Database(tmp_path / "test.db")
    profile = load_profile(default_project_root() / "config" / "profile.yaml")
    engine = DiffEngine(db=db, profile=profile, evaluator=JobMatcher(profile))
    return db, engine


def test_daily_diff_transitions_new_seen_updated_and_repost(tmp_path: Path) -> None:
    db, engine = _setup(tmp_path)
    day1 = datetime(2026, 12, 6, 9, 0, tzinfo=UTC)
    day2 = datetime(2026, 12, 7, 9, 0, tzinfo=UTC)

    p_unchanged = RawJobPosting(
        source="jobsdb",
        source_job_id="JDB-1",
        url="https://hk.jobsdb.com/job/1",
        title="Data Analyst",
        company="HSBC Hong Kong",
        description="SQL, Python, and Tableau dashboards. 1-2 years experience.",
        posted_at=day1 - timedelta(hours=3),
    )
    p_updated = RawJobPosting(
        source="linkedin",
        source_job_id="LI-2",
        url="https://www.linkedin.com/jobs/view/2/",
        title="AI Engineer",
        company="Cathay Pacific",
        description="Build RAG chatbots in Python.",
        posted_at=day1 - timedelta(hours=4),
    )
    p_repost_orig = RawJobPosting(
        source="ctgoodjobs",
        source_job_id="CT-3",
        url="https://www.ctgoodjobs.hk/job/3",
        title="Analytics Consultant",
        company="Deloitte Hong Kong",
        description="Digital transformation and SQL analytics.",
        posted_at=day1 - timedelta(days=4),
    )

    r1 = db.create_run("test", ["jobsdb", "linkedin", "ctgoodjobs"], started_at=day1.isoformat())
    rep1 = engine.ingest_batch([p_unchanged, p_updated, p_repost_orig], run_id=r1, now=day1)
    assert rep1["jobsdb"].new_count == 1
    assert rep1["linkedin"].new_count == 1
    assert rep1["ctgoodjobs"].new_count == 1

    # Same-day second run keeps NEW status
    r1b = db.create_run("test", ["jobsdb"], started_at=(day1 + timedelta(hours=1)).isoformat())
    rep1b = engine.ingest_batch([p_unchanged], run_id=r1b, now=day1 + timedelta(hours=1))
    assert rep1b["jobsdb"].new_count == 1

    # Day 2 run:
    # - p_unchanged transitions NEW -> SEEN
    # - p_updated edits JD + salary -> UPDATED
    # - p_repost_orig reappears on JobsDB with fresh ID and new posted_at -> REPOST
    # - brand new ZA Bank posted on JobsDB + LinkedIn simultaneously -> 1 NEW canonical job with 2 sources!
    p_updated_v2 = p_updated.model_copy(
        update={
            "salary_text": "HKD 36,000",
            "description": "Build RAG chatbots in Python.\nBonus: FastAPI and Dify experience.",
        }
    )
    p_repost_new = RawJobPosting(
        source="jobsdb",
        source_job_id="JDB-399",
        url="https://hk.jobsdb.com/job/399",
        title="Analytics Consultant",
        company="Deloitte Hong Kong Limited",
        description="Digital transformation and SQL analytics.",
        posted_at=day2 - timedelta(hours=2),
    )
    p_cross_jdb = RawJobPosting(
        source="jobsdb",
        source_job_id="JDB-400",
        url="https://hk.jobsdb.com/job/400",
        title="Junior ML Engineer",
        company="ZA Bank",
        description="LightGBM, FastAPI, Docker, Python.",
        posted_at=day2 - timedelta(hours=3),
    )
    p_cross_li = RawJobPosting(
        source="linkedin",
        source_job_id="LI-400",
        url="https://www.linkedin.com/jobs/view/400/",
        title="Junior ML Engineer",
        company="ZA Bank Ltd",
        description="LightGBM, FastAPI, Docker, Python, MLflow.",
        posted_at=day2 - timedelta(hours=1),
    )

    r2 = db.create_run("test", ["jobsdb", "linkedin"], started_at=day2.isoformat())
    rep2 = engine.ingest_batch(
        [p_unchanged, p_updated_v2, p_repost_new, p_cross_jdb, p_cross_li],
        run_id=r2,
        now=day2,
    )
    assert rep2["jobsdb"].seen_count == 1  # JDB-1 moved to SEEN
    assert rep2["linkedin"].updated_count == 1  # LI-2 updated
    assert rep2["jobsdb"].repost_count == 1  # Deloitte caught as REPOST
    assert rep2["jobsdb"].new_count == 1  # ZA Bank NEW
    assert rep2["linkedin"].seen_count == 1  # ZA Bank LI merged into canonical job, not double counted as NEW

    new_jobs = db.query_jobs(tab="new")
    assert len(new_jobs) == 1
    assert new_jobs[0].company == "ZA Bank"
    assert {s.source for s in new_jobs[0].sources} == {"jobsdb", "linkedin"}

    updated_jobs = db.query_jobs(tab="updated")
    assert len(updated_jobs) == 1
    assert "salary" in updated_jobs[0].changed_fields
    diff_chunks = compute_line_diff(
        updated_jobs[0].previous_description_text,
        updated_jobs[0].description_text,
    )
    assert any(c["type"] == "added" and "FastAPI" in c["text"] for c in diff_chunks)

    reposted = db.query_jobs(tab="reposts")
    assert len(reposted) == 1
    assert reposted[0].repost_count == 1


def test_repost_preserves_hidden_triage_and_closes_missing_jobs(tmp_path: Path) -> None:
    db, engine = _setup(tmp_path)
    day1 = datetime(2026, 12, 1, 9, 0, tzinfo=UTC)
    day5 = datetime(2026, 12, 6, 9, 0, tzinfo=UTC)

    job_a = RawJobPosting(
        source="jobsdb",
        source_job_id="JDB-10",
        url="https://hk.jobsdb.com/job/10",
        title="Data Analyst",
        company="Alpha Co",
        description="Python and SQL",
        posted_at=day1,
    )
    r1 = db.create_run("test", ["jobsdb"], started_at=day1.isoformat())
    engine.ingest_batch([job_a], run_id=r1, now=day1)

    stored = db.query_jobs(tab="new")[0]
    db.update_job_triage(stored.id, triage_status="hidden")

    # Same company/role reposted on Day 5 with a brand new ID
    job_a_repost = job_a.model_copy(update={"source_job_id": "JDB-99", "posted_at": day5})
    r2 = db.create_run("test", ["jobsdb"], started_at=day5.isoformat())
    engine.ingest_batch([job_a_repost], run_id=r2, now=day5)

    # Hidden status MUST stay hidden so dismissed jobs do not resurrect into New/Reposts
    assert db.query_jobs(tab="new") == []
    assert db.query_jobs(tab="reposts") == []
    reloaded = db.get_job(stored.id)
    assert reloaded is not None
    assert reloaded.triage_status == "hidden"
    assert reloaded.diff_status == DiffStatus.REPOST.value

    # Reconcile closed jobs 4 days later when JDB-99 is missing from a clean sweep
    day9 = day5 + timedelta(days=4)
    r3 = db.create_run("test", ["jobsdb"], started_at=day9.isoformat())
    closed = engine.reconcile_closed_jobs(
        source="jobsdb",
        seen_source_job_ids=set(),
        run_id=r3,
        grace_days=3,
        now=day9,
    )
    assert closed == 1
    closed_job = db.get_job(stored.id)
    assert closed_job is not None
    assert not closed_job.is_active
    assert closed_job.diff_status == DiffStatus.CLOSED.value


def test_new_jobs_age_out_next_day_and_saved_applied_stay_open(tmp_path: Path) -> None:
    db, engine = _setup(tmp_path)
    day1 = datetime(2026, 12, 1, 9, 0, tzinfo=UTC)
    day2 = datetime(2026, 12, 2, 9, 0, tzinfo=UTC)
    day7 = datetime(2026, 12, 8, 9, 0, tzinfo=UTC)

    p_saved = RawJobPosting(
        source="jobsdb",
        source_job_id="JDB-SAVE",
        url="https://hk.jobsdb.com/job/9001",
        title="AI Engineer",
        company="ZA Bank",
        description="Python, LLM, FastAPI.",
        posted_at=day1,
    )
    p_applied = RawJobPosting(
        source="jobsdb",
        source_job_id="JDB-APPLY",
        url="https://hk.jobsdb.com/job/9002",
        title="Data Scientist",
        company="DBS Bank",
        description="Python, SQL, LightGBM.",
        posted_at=day1,
    )
    p_unreviewed = RawJobPosting(
        source="jobsdb",
        source_job_id="JDB-UNREV",
        url="https://hk.jobsdb.com/job/9003",
        title="Data Analyst",
        company="HK Express",
        description="SQL and Tableau.",
        posted_at=day1,
    )
    r1 = db.create_run("test", ["jobsdb"], started_at=day1.isoformat())
    engine.ingest_batch([p_saved, p_applied, p_unreviewed], run_id=r1, now=day1)

    jobs = {j.company: j for j in db.query_jobs(tab="new")}
    db.update_job_triage(jobs["ZA Bank"].id, triage_status="saved")
    db.update_job_triage(jobs["DBS Bank"].id, triage_status="applied")

    # Day 2 run without p_unreviewed: prior-day NEW ages out to SEEN even if absent from batch
    p_new_day2 = RawJobPosting(
        source="jobsdb",
        source_job_id="JDB-DAY2",
        url="https://hk.jobsdb.com/job/9004",
        title="ML Engineer",
        company="Mox Bank",
        description="PyTorch and Docker.",
        posted_at=day2,
    )
    r2 = db.create_run("test", ["jobsdb"], started_at=day2.isoformat())
    engine.ingest_batch([p_new_day2], run_id=r2, now=day2)

    new_companies = {j.company for j in db.query_jobs(tab="new")}
    assert new_companies == {"Mox Bank"}
    unrev = db.get_job(jobs["HK Express"].id)
    assert unrev is not None
    assert unrev.diff_status == DiffStatus.SEEN.value

    # Reconcile closed jobs 6 days later: saved & applied stay active, unreviewed closes
    r3 = db.create_run("test", ["jobsdb"], started_at=day7.isoformat())
    closed = engine.reconcile_closed_jobs(
        source="jobsdb",
        seen_source_job_ids=set(),
        run_id=r3,
        grace_days=3,
        now=day7,
    )
    assert closed == 2  # HK Express + Mox Bank
    assert db.get_job(jobs["ZA Bank"].id).is_active is True
    assert db.get_job(jobs["DBS Bank"].id).is_active is True
    assert db.get_job(jobs["HK Express"].id).is_active is False
