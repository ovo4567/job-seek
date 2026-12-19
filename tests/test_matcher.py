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


def test_hk_flexible_seniority_and_intern_filtering() -> None:
    matcher = _make_matcher()
    now = datetime(2026, 12, 7, 12, 0, tzinfo=UTC)

    allowed_titles = [
        ("(Senior) Data Analyst", 3.0),
        ("Business Analyst / Senior Business Analyst", 2.0),
        ("AI Engineer Lead / AI Engineer", 2.0),
        ("Assistant Financial Crime Risk Investigations Manager", 2.0),
        ("Senior Data Analyst (Data Mining)", 2.0),
        ("Senior Programmer / Analyst Programmer", None),
        ("Senior / Engineer", 3.0),
        ("Consultant/ Senior Consultant / Manager (Data Business Analyst) - Engineering - Hong Kong", None),
        ("(Senior) Consultant/ Manager (Data Analyst) - Engineering - Hong Kong", None),
        ("Analyst/Consultant/Senior Consultant - Regulatory & Financial Risk", None),
    ]
    for title, yoe in allowed_titles:
        res = matcher.evaluate(
            title=title,
            company="Bank of China (Hong Kong)",
            location="Hong Kong",
            description="Python, SQL, data analytics.",
            min_yoe=yoe,
            max_yoe=None,
            posted_at=now - timedelta(days=1),
            query_track_hint="Data",
            muted_companies=set(),
            now=now,
        )
        assert not res["is_noise"], f"Expected {title!r} (yoe={yoe}) to pass, got {res['noise_reason']}"

    filtered_titles = [
        ("Senior AI / ML Engineer", 3.0),
        ("Senior Supply Chain Specialist / Senior Order Management Specialist", None),
        ("(Senior) Application Development Manager", 5.0),
        ("Senior Consultant / Manager / Senior Manager (Finance Data AI)", None),
        ("Sr.Manager/Manager - Hong Kong", None),
        ("Backend Engineer Intern", None),
    ]
    for title, yoe in filtered_titles:
        res = matcher.evaluate(
            title=title,
            company="Tech Co",
            location="Hong Kong",
            description="Python and SQL.",
            min_yoe=yoe,
            max_yoe=None,
            posted_at=now - timedelta(days=1),
            query_track_hint="AI / ML",
            muted_companies=set(),
            now=now,
        )
        assert res["is_noise"], f"Expected {title!r} (yoe={yoe}) to be filtered"

    intl = matcher.evaluate(
        title="International Operations Data Analyst",
        company="HK Express",
        location="Hong Kong",
        description="Python and SQL.",
        min_yoe=1.0,
        max_yoe=2.0,
        posted_at=now - timedelta(days=1),
        query_track_hint="Analyst",
        muted_companies=set(),
        now=now,
    )
    assert not intl["is_noise"]


def test_agency_detection_and_track_classification() -> None:
    matcher = _make_matcher()
    now = datetime(2026, 12, 7, 12, 0, tzinfo=UTC)

    for comp, desc in [
        ("Michael Page", "Python data analyst role."),
        ("CL Technical Services Limited", "AI engineer role."),
        ("Boutique Advisory Co", "Our client, a global investment bank, seeks a Python engineer."),
    ]:
        res = matcher.evaluate(
            title="AI Engineer",
            company=comp,
            location="Hong Kong",
            description=desc,
            min_yoe=1.0,
            max_yoe=3.0,
            posted_at=now - timedelta(hours=4),
            query_track_hint="AI / ML",
            muted_companies=set(),
            now=now,
        )
        assert res["is_agency"], f"Expected agency=True for {comp!r}"

    for direct_comp, desc in [
        ("Accenture", "Our client in banking is hiring a data consultant."),
        ("Deloitte", "Technology advisory for our client transformation program."),
        ("KPMG", "Data & AI advisory."),
        ("DBS Bank", "In-house Python and LLM engineering team."),
    ]:
        res = matcher.evaluate(
            title="Data & AI Consultant",
            company=direct_comp,
            location="Hong Kong",
            description=desc,
            min_yoe=1.0,
            max_yoe=3.0,
            posted_at=now - timedelta(hours=4),
            query_track_hint="Consultant",
            muted_companies=set(),
            now=now,
        )
        assert not res["is_agency"], f"Expected agency=False for {direct_comp!r}, got {res['agency_reason']}"

    swe = matcher.evaluate(
        title="Backend Python Developer",
        company="ZA Bank",
        location="Hong Kong",
        description="Build FastAPI microservices, collaborate with product analysts and QA analysts.",
        min_yoe=1.0,
        max_yoe=3.0,
        posted_at=now - timedelta(hours=4),
        query_track_hint="AI / ML",
        muted_companies=set(),
        now=now,
    )
    assert swe["primary_track"] != "Analyst"


def test_graduate_and_management_trainee_classification_and_noise() -> None:
    matcher = _make_matcher()
    now = datetime(2026, 12, 7, 12, 0, tzinfo=UTC)

    tech_gt = matcher.evaluate(
        title="Technology Graduate Trainee (AI & Data)",
        company="HSBC",
        location="Hong Kong",
        description="Build Python, SQL, and GenAI pipelines in rotational teams.",
        min_yoe=0.0,
        max_yoe=1.0,
        posted_at=now - timedelta(hours=5),
        query_track_hint="Graduate / MT",
        muted_companies=set(),
        now=now,
    )
    assert not tech_gt["is_noise"]
    assert "Graduate / MT" in tech_gt["tracks"]
    assert "AI / ML" in tech_gt["tracks"] or "Data" in tech_gt["tracks"]

    mt_bank = matcher.evaluate(
        title="Management Trainee Programme (Banking & Analytics)",
        company="Bank of China (Hong Kong)",
        location="Hong Kong",
        description="Rotational graduate trainee program across digital banking.",
        min_yoe=0.0,
        max_yoe=1.0,
        posted_at=now - timedelta(hours=5),
        query_track_hint="Graduate / MT",
        muted_companies=set(),
        now=now,
    )
    assert not mt_bank["is_noise"]
    assert mt_bank["primary_track"] == "Graduate / MT"

    for non_target in [
        "Hotel Management Trainee",
        "Quantity Surveying Graduate Trainee",
    ]:
        res = matcher.evaluate(
            title=non_target,
            company="Hospitality / Construction Co",
            location="Hong Kong",
            description="Rotational trainee program.",
            min_yoe=0.0,
            max_yoe=1.0,
            posted_at=now - timedelta(hours=5),
            query_track_hint="Graduate / MT",
            muted_companies=set(),
            now=now,
        )
        assert res["is_noise"], f"Expected {non_target!r} to be filtered"
