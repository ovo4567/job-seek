"""Tests for shortlist, job-info, mark-applied CLI commands and workspace skill."""

from __future__ import annotations

import json
import shutil
from pathlib import Path

import pytest
import yaml
from click.testing import CliRunner

from jobseek.cli import main
from jobseek.config import AppSettings, default_project_root, load_profile
from jobseek.db import Database
from jobseek.models import RawJobPosting
from jobseek.pipeline import JobPipeline


def _seed_test_db(tmp_path: Path) -> tuple[AppSettings, Database]:
    profile_copy = tmp_path / "profile.yaml"
    shutil.copy(default_project_root() / "config" / "profile.yaml", profile_copy)
    settings = AppSettings(
        project_root=default_project_root(),
        db_path=tmp_path / "cli-test.db",
        profile_path=profile_copy,
    )
    db = Database(settings.resolved_db_path)
    profile = load_profile(profile_copy)
    pipeline = JobPipeline(db=db, profile=profile, settings=settings)

    pipeline.ingest_postings(
        [
            RawJobPosting(
                source="jobsdb",
                source_job_id="1001",
                url="https://hk.jobsdb.com/job/1001",
                title="AI Engineer",
                company="ZA Bank",
                location="Hong Kong",
                description="Python, LLM, RAG, Dify, FastAPI.",
                query_track_hint="AI / ML",
            ),
            RawJobPosting(
                source="linkedin",
                source_job_id="2002",
                url="https://www.linkedin.com/jobs/view/2002/",
                title="Data Analyst",
                company="HSBC",
                location="Hong Kong",
                description="SQL, Python, Tableau.",
                query_track_hint="Analyst",
            ),
        ],
        trigger_type="cli_test",
    )
    jobs = db.query_jobs(tab="new", sort="fit_score")
    saved_target = next(j for j in jobs if j.company == "ZA Bank")
    db.update_job_triage(saved_target.id, triage_status="saved", notes="Initial JD note")
    return settings, db


def test_shortlist_job_info_and_mark_applied_cli(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    settings, db = _seed_test_db(tmp_path)
    profile = load_profile(settings.resolved_profile_path)
    pipeline = JobPipeline(db=db, profile=profile, settings=settings)
    monkeypatch.setattr("jobseek.cli._make_pipeline", lambda: (settings, db, pipeline))

    runner = CliRunner()

    # shortlist --json only returns saved jobs
    res_list = runner.invoke(main, ["shortlist", "--json"])
    assert res_list.exit_code == 0, res_list.output
    items = json.loads(res_list.output)
    assert len(items) == 1
    assert items[0]["company"] == "ZA Bank"
    assert items[0]["sources"][0]["url"] == "https://hk.jobsdb.com/job/1001"
    assert items[0]["recommended_cv"]["slug"] == "ai_ml"
    job_id = items[0]["id"]

    # Human-readable shortlist
    res_text = runner.invoke(main, ["shortlist"])
    assert res_text.exit_code == 0
    assert f"#{job_id}" in res_text.output
    assert "ZA Bank" in res_text.output

    # job-info --json & missing ID error
    res_info = runner.invoke(main, ["job-info", str(job_id), "--json"])
    assert res_info.exit_code == 0
    detail = json.loads(res_info.output)
    assert detail["title"] == "AI Engineer"
    assert "Dify" in detail["description_text"]

    res_missing = runner.invoke(main, ["job-info", "999999"])
    assert res_missing.exit_code != 0

    # mark-applied appends notes without overwriting existing notes and records cv-variant
    res_mark = runner.invoke(
        main,
        [
            "mark-applied",
            str(job_id),
            "--cv-variant",
            "ai_ml",
            "--notes",
            "Submitted via Chrome DevTools",
        ],
    )
    assert res_mark.exit_code == 0, res_mark.output
    assert "applied" in res_mark.output

    updated = db.get_job(job_id)
    assert updated is not None
    assert updated.triage_status == "applied"
    assert updated.application_stage == "applied"
    assert updated.cv_variant_used == "ai_ml"
    assert "Initial JD note" in updated.notes
    assert "Submitted via Chrome DevTools" in updated.notes

    # After marking applied, shortlist is empty
    res_empty = runner.invoke(main, ["shortlist"])
    assert res_empty.exit_code == 0
    assert "No shortlisted jobs found" in res_empty.output


def test_apply_shortlist_workspace_skill_frontmatter() -> None:
    skill_path = default_project_root() / ".agents" / "skills" / "apply-shortlist" / "SKILL.md"
    assert skill_path.is_file()
    raw = skill_path.read_text(encoding="utf-8")
    assert raw.startswith("---\n")
    fm_block = raw.split("---\n", 2)[1]
    fm = yaml.safe_load(fm_block)
    assert fm["name"] == "apply-shortlist"
    assert isinstance(fm["description"], str) and len(fm["description"]) > 20
