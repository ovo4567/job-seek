"""Tests for JobMatcher track classification, noise filtering, and CV scoring."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

from jobseek.config import default_project_root, load_profile
from jobseek.matcher import JobMatcher


def _make_matcher() -> JobMatcher:
    profile = load_profile(default_project_root() / "config" / "profile.yaml")
    return JobMatcher(profile)


def test_high_fit_ai_role_scores_well_and_is_not_noise() -> None:
    matcher = _make_matcher()
    now = datetime(2026, 12, 7, 12, 0, tzinfo=UTC)
    res = matcher.evaluate(
        title="Associate AI / LLM Engineer",
        company="ZA Bank",
        location="Quarry Bay, Hong Kong (Hybrid)",
        description=(
            "Build LLM workflows and RAG pipelines in Python, FastAPI, Dify, and Docker. "
            "1-3 years experience; SQL, CI/CD, GitHub Actions, Cantonese and English."
        ),
        min_yoe=1.0,
        max_yoe=3.0,
        posted_at=now - timedelta(hours=6),
        query_track_hint="AI / ML",
        muted_companies=set(),
        now=now,
    )
    assert res["primary_track"] == "AI / ML"
    assert not res["is_noise"]
    assert not res["is_stale"]
    assert res["fit_score"] >= 80
    assert "python" in res["matched_skills"]
    assert "dify" in res["matched_skills"]


def test_seniority_and_hk_noise_filters_respect_word_boundaries() -> None:
    matcher = _make_matcher()
    now = datetime(2026, 12, 7, 12, 0, tzinfo=UTC)

    # "Data Management" must NOT trigger "manager" seniority noise
    mgmt = matcher.evaluate(
        title="Junior Data Management Analyst",
        company="HSBC",
        location="Hong Kong",
        description="SQL and Python ETL data quality checks. 1-2 years experience.",
        min_yoe=1.0,
        max_yoe=2.0,
        posted_at=now - timedelta(days=1),
        query_track_hint="Analyst",
        muted_companies=set(),
        now=now,
    )
    assert not mgmt["is_noise"]

    senior = matcher.evaluate(
        title="Senior Data Scientist",
        company="HSBC",
        location="Hong Kong",
        description="Lead ML models, 6+ years experience.",
        min_yoe=6.0,
        max_yoe=None,
        posted_at=now - timedelta(days=1),
        query_track_hint="Data",
        muted_companies=set(),
        now=now,
    )
    assert senior["is_noise"]
    assert "Seniority" in senior["noise_reason"]

    prop = matcher.evaluate(
        title="Property Consultant",
        company="Midland Realty",
        location="Hong Kong",
        description="Sales consultant role.",
        min_yoe=0.0,
        max_yoe=2.0,
        posted_at=now - timedelta(days=1),
        query_track_hint="Consultant",
        muted_companies=set(),
        now=now,
    )
    assert prop["is_noise"]
    assert "Noise title" in prop["noise_reason"]


def test_stale_post_and_muted_company_are_flagged() -> None:
    matcher = _make_matcher()
    now = datetime(2026, 12, 7, 12, 0, tzinfo=UTC)

    old = matcher.evaluate(
        title="Data Analyst",
        company="ABC Corp",
        location="Hong Kong",
        description="SQL and Tableau",
        min_yoe=1.0,
        max_yoe=2.0,
        posted_at=now - timedelta(days=15),
        query_track_hint="Analyst",
        muted_companies=set(),
        now=now,
    )
    assert old["is_stale"]
    assert "Stale" in old["noise_reason"]

    # Date-only midnight timestamp exactly 7 calendar days ago stays inside 7-day window
    day7_midnight = datetime(2026, 11, 30, 0, 0, tzinfo=UTC)
    edge = matcher.evaluate(
        title="Data Analyst",
        company="ABC Corp",
        location="Hong Kong",
        description="SQL and Tableau",
        min_yoe=1.0,
        max_yoe=2.0,
        posted_at=day7_midnight,
        query_track_hint="Analyst",
        muted_companies=set(),
        now=now,
    )
    assert not edge["is_stale"]

    muted = matcher.evaluate(
        title="Data Analyst",
        company="Spam Recruiter Ltd",
        location="Hong Kong",
        description="SQL and Python",
        min_yoe=1.0,
        max_yoe=2.0,
        posted_at=now - timedelta(days=1),
        query_track_hint="Analyst",
        muted_companies={"spam recruiter"},
        now=now,
    )
    assert muted["is_noise"]
    assert muted["noise_reason"] == "Muted company"
