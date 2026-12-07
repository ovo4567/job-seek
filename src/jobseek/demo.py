"""Realistic 2-day HK demo snapshot generator so users can verify diffing immediately."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Any

from jobseek.models import RawJobPosting
from jobseek.pipeline import JobPipeline


def seed_demo_snapshots(pipeline: JobPipeline) -> dict[str, Any]:
    """Seed two sequential snapshots (Yesterday vs Today) clearly tagged as demo data."""
    now = datetime.now(UTC)
    yesterday = now - timedelta(days=1, hours=2)

    day1_postings = [
        RawJobPosting(
            source="jobsdb",
            source_job_id="DEMO-JDB-1001",
            url="https://hk.jobsdb.com/job/DEMO-JDB-1001",
            title="Data Scientist - GenAI & Risk Analytics",
            company="HSBC Hong Kong",
            location="Central, Hong Kong",
            salary_text="HKD 34,000 - 42,000 / month",
            work_mode="Hybrid",
            posted_at=yesterday - timedelta(days=1),
            query_track_hint="Data",
            description=(
                "Build Python and SQL ML models for banking risk and customer analytics. "
                "1-3 years experience with scikit-learn, LightGBM, FastAPI, Docker, and LLM/RAG workflows."
            ),
        ),
        RawJobPosting(
            source="linkedin",
            source_job_id="DEMO-LI-2001",
            url="https://www.linkedin.com/jobs/view/DEMO-LI-2001/",
            title="Junior Business Intelligence Analyst",
            company="Cathay Pacific Airways",
            location="Hong Kong International Airport (Hybrid)",
            salary_text="",
            work_mode="Hybrid",
            posted_at=yesterday - timedelta(days=2),
            query_track_hint="Analyst",
            description=(
                "Develop Tableau and Power BI dashboards for aviation commercial teams. "
                "0-2 years experience in SQL, Python, ETL pipelines, and KPI standardisation."
            ),
        ),
        RawJobPosting(
            source="ctgoodjobs",
            source_job_id="DEMO-CT-3001",
            url="https://www.ctgoodjobs.hk/job/DEMO-CT-3001",
            title="Analytics & AI Consultant (Associate)",
            company="Deloitte Consulting Hong Kong",
            location="Admiralty, Hong Kong",
            salary_text="HKD 28,000 - 35,000 / month",
            work_mode="Hybrid",
            posted_at=yesterday - timedelta(days=4),
            query_track_hint="Consultant",
            description=(
                "Partner with banking and insurance clients on digital transformation, GenAI PoCs, "
                "requirements gathering, SQL/Python analytics, and governance. Fresh graduates welcome."
            ),
        ),
    ]

    day1_res = pipeline.ingest_postings(
        day1_postings,
        trigger_type="demo",
        sources=["jobsdb", "linkedin", "ctgoodjobs"],
        now=yesterday,
        is_demo=True,
    )

    # Simulate Day 2:
    # - HSBC stays identical -> transitions NEW -> SEEN (hidden from New Today!)
    # - Cathay Pacific adds salary & updated LLM/automation bullets -> UPDATED!
    # - Deloitte appears with a brand-new JobsDB ID -> caught as REPOST!
    # - ZA Bank appears on BOTH JobsDB and LinkedIn -> merged into 1 NEW canonical card!
    # - AIA, PwC, Standard Chartered -> brand NEW today
    # - Senior / Property Consultant / 18d-old -> auto-filtered into Filtered tab
    day2_postings = [
        day1_postings[0],
        RawJobPosting(
            source="linkedin",
            source_job_id="DEMO-LI-2001",
            url="https://www.linkedin.com/jobs/view/DEMO-LI-2001/",
            title="Junior Business Intelligence Analyst",
            company="Cathay Pacific Airways",
            location="Hong Kong International Airport (Hybrid)",
            salary_text="HKD 29,000 - 34,000 / month",
            work_mode="Hybrid",
            posted_at=yesterday - timedelta(days=2),
            query_track_hint="Analyst",
            description=(
                "Develop Tableau and Power BI dashboards for aviation commercial teams.\n"
                "0-2 years experience in SQL, Python, ETL pipelines, and KPI standardisation.\n"
                "Bonus: experience with UiPath RPA or automated reporting workflows and LLM insights."
            ),
        ),
        RawJobPosting(
            source="jobsdb",
            source_job_id="DEMO-JDB-3999",
            url="https://hk.jobsdb.com/job/DEMO-JDB-3999",
            title="Analytics & AI Consultant (Associate)",
            company="Deloitte Consulting Hong Kong",
            location="Admiralty, Hong Kong",
            salary_text="HKD 28,000 - 35,000 / month",
            work_mode="Hybrid",
            posted_at=now - timedelta(hours=3),
            query_track_hint="Consultant",
            description=(
                "Partner with banking and insurance clients on digital transformation, GenAI PoCs, "
                "requirements gathering, SQL/Python analytics, and governance. Fresh graduates welcome."
            ),
        ),
        RawJobPosting(
            source="jobsdb",
            source_job_id="DEMO-JDB-4001",
            url="https://hk.jobsdb.com/job/DEMO-JDB-4001",
            title="Associate AI / LLM Engineer (Python & Agentic Workflows)",
            company="ZA Bank",
            location="Quarry Bay, Hong Kong",
            salary_text="HKD 35,000 - 45,000 / month",
            work_mode="Hybrid",
            posted_at=now - timedelta(hours=4),
            query_track_hint="AI / ML",
            description=(
                "Build production LLM workflows, RAG pipelines, document intelligence, and deterministic "
                "Python validation checks using Dify, FastAPI, Docker, and GitHub Actions CI/CD. "
                "1-3 years experience (fresh graduates with strong GenAI projects welcome). Cantonese & English."
            ),
        ),
        RawJobPosting(
            source="linkedin",
            source_job_id="DEMO-LI-4001",
            url="https://www.linkedin.com/jobs/view/DEMO-LI-4001/",
            title="Associate AI / LLM Engineer (Python & Agentic Workflows)",
            company="ZA Bank Limited",
            location="Quarry Bay, Hong Kong",
            salary_text="",
            work_mode="Hybrid",
            posted_at=now - timedelta(hours=2),
            query_track_hint="AI / ML",
            description=(
                "Build production LLM workflows, RAG pipelines, document intelligence, and deterministic "
                "Python validation checks using Dify, FastAPI, Docker, and CI/CD. 1-3 years experience."
            ),
        ),
        RawJobPosting(
            source="ctgoodjobs",
            source_job_id="DEMO-CT-5001",
            url="https://www.ctgoodjobs.hk/job/DEMO-CT-5001",
            title="Data & Decision Analytics Analyst (Claims & Pricing)",
            company="AIA Hong Kong",
            location="Causeway Bay, Hong Kong",
            salary_text="HKD 28,000 - 36,000 / month",
            work_mode="Hybrid",
            posted_at=now - timedelta(hours=6),
            query_track_hint="Data",
            description=(
                "Consolidate regional insurance datasets with SQL, Python, Pandas, and BigQuery. "
                "Build Tableau dashboards, automated data quality checks, and statistical models. "
                "0-2 years experience; BSc in Decision Analytics, Statistics, or Data Science."
            ),
        ),
        RawJobPosting(
            source="linkedin",
            source_job_id="DEMO-LI-6001",
            url="https://www.linkedin.com/jobs/view/DEMO-LI-6001/",
            title="Digital Transformation & AI Consultant (Junior Associate)",
            company="PwC Hong Kong",
            location="Central, Hong Kong",
            salary_text="HKD 30,000 - 38,000 / month",
            work_mode="Hybrid",
            posted_at=now - timedelta(hours=9),
            query_track_hint="Consultant",
            description=(
                "Advise FSI clients on intelligent automation (UiPath RPA), GenAI agent adoption, "
                "stakeholder workshops, and ROI scoring with Python and SQL. Fluent English, Cantonese, Mandarin."
            ),
        ),
        RawJobPosting(
            source="jobsdb",
            source_job_id="DEMO-JDB-7001",
            url="https://hk.jobsdb.com/job/DEMO-JDB-7001",
            title="Quantitative & Risk Data Analyst (Model Governance)",
            company="Standard Chartered Bank",
            location="Kwun Tong, Hong Kong",
            salary_text="HKD 32,000 - 40,000 / month",
            work_mode="Hybrid",
            posted_at=now - timedelta(days=1),
            query_track_hint="Analyst",
            description=(
                "Support model validation, Evidently drift monitoring, SQL/Python ETL contracts, "
                "and LightGBM/XGBoost scoring pipelines. 1-3 years experience."
            ),
        ),
        RawJobPosting(
            source="linkedin",
            source_job_id="DEMO-LI-8001",
            url="https://www.linkedin.com/jobs/view/DEMO-LI-8001/",
            title="Senior Lead Machine Learning Architect",
            company="Crypto.com",
            location="Hong Kong",
            posted_at=now - timedelta(hours=5),
            query_track_hint="AI / ML",
            description="Requires minimum 8+ years production ML leadership, Spark, Kubernetes, Scala.",
        ),
        RawJobPosting(
            source="ctgoodjobs",
            source_job_id="DEMO-CT-9001",
            url="https://www.ctgoodjobs.hk/job/DEMO-CT-9001",
            title="Property Consultant (New Launch Sales)",
            company="Midland Realty",
            location="Tsim Sha Tsui, Hong Kong",
            posted_at=now - timedelta(hours=7),
            query_track_hint="Consultant",
            description="High commission property sales consultant in Kowloon.",
        ),
        RawJobPosting(
            source="jobsdb",
            source_job_id="DEMO-JDB-9501",
            url="https://hk.jobsdb.com/job/DEMO-JDB-9501",
            title="Data Analyst (E-Commerce)",
            company="HKTVmall",
            location="Tseung Kwan O, Hong Kong",
            posted_at=now - timedelta(days=18),
            query_track_hint="Analyst",
            description="Python, SQL, Tableau e-commerce reporting analyst.",
        ),
    ]

    day2_res = pipeline.ingest_postings(
        day2_postings,
        trigger_type="demo",
        sources=["jobsdb", "linkedin", "ctgoodjobs"],
        now=now,
        is_demo=True,
    )
    return {"day1": day1_res, "day2": day2_res}
