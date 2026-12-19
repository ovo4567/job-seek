"""End-to-end FastAPI endpoint tests for JobSeek."""

from __future__ import annotations

import shutil
import sqlite3
from pathlib import Path

from fastapi.testclient import TestClient

from jobseek.api import create_app
from jobseek.config import AppSettings, default_project_root
from jobseek.connectors.jobsdb import JobsDBConnector
from jobseek.db import Database


def _make_test_client(tmp_path: Path) -> TestClient:
    profile_copy = tmp_path / "profile.yaml"
    shutil.copy(default_project_root() / "config" / "profile.yaml", profile_copy)
    settings = AppSettings(
        project_root=default_project_root(),
        db_path=tmp_path / "jobseek-test.db",
        profile_path=profile_copy,
        candidate_path=tmp_path / "candidate.md",
    )
    app = create_app(settings)
    return TestClient(app)


def test_demo_seed_tabs_triage_mute_and_cleanup(tmp_path: Path) -> None:
    client = _make_test_client(tmp_path)

    assert client.get("/").status_code == 200
    assert client.get("/api/health").json()["status"] == "ok"

    # Seed 2-day demo diff
    seed_resp = client.post("/api/demo/seed")
    assert seed_resp.status_code == 200

    stats = client.get("/api/stats").json()
    assert stats["has_demo_data"] is True
    assert stats["new_today"] == 4
    assert stats["updated"] == 1
    assert stats["reposts"] == 1
    assert stats["filtered"] == 3  # Senior + Property Consultant + 18d stale

    # Verify New Today defaults exclude HSBC (unchanged) and noise/old
    new_jobs = client.get("/api/jobs?tab=new").json()
    companies = {j["company"] for j in new_jobs}
    assert "ZA Bank" in companies
    assert "HSBC Hong Kong" not in companies
    assert "Midland Realty" not in companies

    # Verify Updated tab includes line diff chunks
    upd_jobs = client.get("/api/jobs?tab=updated").json()
    assert len(upd_jobs) == 1
    detail = client.get(f"/api/jobs/{upd_jobs[0]['id']}").json()
    assert any(chunk["type"] == "added" for chunk in detail["diff_chunks"])

    # Triage save & applied
    target_id = new_jobs[0]["id"]
    patched = client.patch(
        f"/api/jobs/{target_id}",
        json={"triage_status": "applied", "notes": "Sent tailored GenAI CV"},
    ).json()
    assert patched["triage_status"] == "applied"
    assert patched["application_stage"] == "applied"
    assert client.get("/api/stats").json()["applied"] == 1

    # Mute and unmute company
    client.post("/api/companies/mute", json={"company_name": "AIA Hong Kong"})
    assert all(j["company"] != "AIA Hong Kong" for j in client.get("/api/jobs?tab=new").json())
    client.delete("/api/companies/mute/aia")

    # Clear demo removes only demo data
    cleared = client.delete("/api/demo").json()
    assert cleared["deleted_jobs"] > 0
    assert client.get("/api/stats").json()["has_demo_data"] is False


def test_browser_ingest_email_ingest_and_profile_reevaluation(tmp_path: Path) -> None:
    client = _make_test_client(tmp_path)

    # Ingest via browser capture endpoint
    resp = client.post(
        "/api/ingest/browser",
        json={
            "page_url": "https://www.linkedin.com/jobs/search/",
            "jobs": [
                {
                    "url": "https://www.linkedin.com/jobs/view/4111222333/",
                    "title": "Associate Data Scientist",
                    "company": "Mox Bank",
                    "location": "Hong Kong",
                    "description": "Python, SQL, LightGBM, FastAPI. 2-4 years experience.",
                    "posted_label": "1 day ago",
                }
            ],
        },
    )
    assert resp.status_code == 200
    assert resp.json()["new"] == 1

    # Ingest via pasted email alert text
    txt_resp = client.post(
        "/api/ingest/email-text",
        json={
            "content": "AI Consultant\nhttps://hk.jobsdb.com/job/90112233\n",
        },
    )
    assert txt_resp.status_code == 200
    assert txt_resp.json()["new"] == 1

    # Lower max_yoe_allowed to 1.0 and re-evaluate -> Mox Bank (min_yoe=2.0) gets filtered!
    profile = client.get("/api/profile").json()
    profile["filters"]["max_yoe_allowed"] = 1.0
    upd = client.put("/api/profile", json=profile)
    assert upd.status_code == 200
    assert upd.json()["re_evaluated"] >= 2

    filtered = client.get("/api/jobs?tab=filtered").json()
    assert any(j["company"] == "Mox Bank" for j in filtered)

    # Verify quick-launch bookmarklet links and Google Jobs browser capture / source filtering
    bm_resp = client.get("/api/bookmarklet").json()
    assert bm_resp["bookmarklet"].startswith("javascript:")
    assert len(bm_resp["google_jobs_links"]) >= 1
    assert "ibp=htl;jobs" in bm_resp["google_jobs_links"][0]["url"]

    gj_ingest = client.post(
        "/api/ingest/browser",
        json={
            "page_url": "https://www.google.com/search?q=ai+engineer+hong+kong&ibp=htl;jobs",
            "jobs": [
                {
                    "source": "google_jobs",
                    "source_job_id": "GJob998877",
                    "url": "https://careers.cathaypacific.com/jobs/ai-engineer-998877",
                    "title": "AI Engineer (GenAI)",
                    "company": "Cathay Pacific",
                    "location": "Hong Kong",
                    "description": "Python, LLM, RAG, FastAPI. Fresh graduates welcome.",
                    "posted_label": "a day ago",
                }
            ],
        },
    )
    assert gj_ingest.status_code == 200
    assert gj_ingest.json()["new"] == 1

    gj_jobs = client.get("/api/jobs?tab=new&source=google_jobs").json()
    assert len(gj_jobs) == 1
    assert gj_jobs[0]["company"] == "Cathay Pacific"
    assert gj_jobs[0]["sources"][0]["source"] == "google_jobs"


def test_candidate_profile_endpoints(tmp_path: Path) -> None:
    client = _make_test_client(tmp_path)

    # Health exposes candidate_ready status
    health = client.get("/api/health").json()
    assert health["status"] == "ok"
    assert health["candidate_ready"] is False

    # GET candidate returns scaffolded default before file exists; PUT validates & writes
    cand_get = client.get("/api/candidate").json()
    assert "Wong Chi Ho Alex" in cand_get["raw_markdown"]
    assert cand_get["validation"]["exists"] is False

    bad_put = client.put("/api/candidate", json={"raw_markdown": "---\nbad: [unclosed\n---\n"})
    assert bad_put.status_code == 400

    resume = tmp_path / "cv.pdf"
    resume.write_bytes(b"%PDF-1.4")
    good_put = client.put(
        "/api/candidate",
        json={
            "raw_markdown": (
                f'---\nfull_name: "Alex Wong"\nemail: "alex@hku.hk"\n'
                f'phone_number: "91234567"\nlinkedin_url: "https://linkedin.com/in/alex"\n'
                f'expected_salary_hkd_monthly: "28000"\nresume_pdf_path: "{resume}"\n---\n# Bio\nReady\n'
            )
        },
    )
    assert good_put.status_code == 200
    assert good_put.json()["validation"]["ready"] is True
    assert client.get("/api/health").json()["candidate_ready"] is True


def test_employer_filter_on_demand_enrich_and_legacy_db_migration(
    tmp_path: Path, monkeypatch
) -> None:
    # Simulate legacy DB missing is_agency and agency_reason columns
    legacy_db = tmp_path / "legacy.db"
    with sqlite3.connect(legacy_db) as conn:
        conn.executescript(
            """
            CREATE TABLE fetch_runs (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                started_at TEXT NOT NULL,
                completed_at TEXT,
                trigger_type TEXT NOT NULL,
                sources_json TEXT NOT NULL,
                status TEXT NOT NULL,
                summary_json TEXT NOT NULL DEFAULT '{}',
                is_demo INTEGER NOT NULL DEFAULT 0
            );
            CREATE TABLE canonical_jobs (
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
                is_demo INTEGER NOT NULL DEFAULT 0
            );
            """
        )
    migrated_db = Database(legacy_db)
    with migrated_db.connect() as conn:
        cols = {str(r["name"]) for r in conn.execute("PRAGMA table_info(canonical_jobs)").fetchall()}
    assert {"is_agency", "agency_reason"} <= cols

    client = _make_test_client(tmp_path)
    ingest = client.post(
        "/api/ingest/browser",
        json={
            "page_url": "https://hk.jobsdb.com/data-analyst-jobs",
            "jobs": [
                {
                    "url": "https://hk.jobsdb.com/job/70011122",
                    "title": "AI Engineer",
                    "company": "ZA Bank",
                    "description": "Short snippet.",
                    "posted_label": "1 day ago",
                },
                {
                    "url": "https://hk.jobsdb.com/job/70011123",
                    "title": "Data Analyst",
                    "company": "Michael Page",
                    "description": "Python and SQL.",
                    "posted_label": "1 day ago",
                },
            ],
        },
    )
    assert ingest.status_code == 200

    direct_jobs = client.get("/api/jobs?tab=new&employer_type=direct").json()
    agency_jobs = client.get("/api/jobs?tab=new&employer_type=agency").json()
    assert [j["company"] for j in direct_jobs] == ["ZA Bank"]
    assert [j["company"] for j in agency_jobs] == ["Michael Page"]
    assert agency_jobs[0]["is_agency"] is True

    async def fake_enrich_single(self, url: str, source_job_id: str) -> dict:
        return {
            "status": "ok",
            "description": (
                "Build production LLM workflows and RAG pipelines in Python, FastAPI, Dify, and Docker. "
                "1-2 years experience with SQL and GitHub Actions."
            ),
            "salary_text": "HKD 35,000 - 42,000",
        }

    monkeypatch.setattr(JobsDBConnector, "enrich_single", fake_enrich_single)
    target_id = direct_jobs[0]["id"]
    enriched = client.post(f"/api/jobs/{target_id}/enrich")
    assert enriched.status_code == 200
    body = enriched.json()
    assert body["status"] == "ok"
    assert body["job"]["fit_score"] > direct_jobs[0]["fit_score"]
    assert "dify" in body["job"]["matched_skills"]
    assert body["job"]["salary_text"] == "HKD 35,000 - 42,000"


def test_conversion_endpoints_referral_tracking_and_cv_variants(tmp_path: Path) -> None:
    client = _make_test_client(tmp_path)
    ingest = client.post(
        "/api/ingest/browser",
        json={
            "page_url": "https://hk.jobsdb.com/ai-engineer-jobs",
            "jobs": [
                {
                    "url": "https://hk.jobsdb.com/job/77711100",
                    "title": "Associate AI / LLM Engineer",
                    "company": "ZA Bank Limited",
                    "description": "Python, LLM, RAG, Dify, FastAPI.",
                    "posted_label": "1 day ago",
                }
            ],
        },
    )
    assert ingest.status_code == 200
    job_id = client.get("/api/jobs?tab=new").json()[0]["id"]

    # Detail response includes recommended_cv & warm_paths
    detail = client.get(f"/api/jobs/{job_id}").json()
    assert detail["recommended_cv"]["slug"] == "ai_ml"
    assert detail["warm_paths"]["company_query"] == "ZA Bank"
    assert len(detail["warm_paths"]["links"]) >= 3
    assert "ZA Bank" in detail["warm_paths"]["drafts"]["alumni"]

    # Patch referral tracking & cv_variant_used
    patched = client.patch(
        f"/api/jobs/{job_id}",
        json={
            "referral_status": "messaged",
            "referral_contact": "Jane Doe (HKU '21)",
            "cv_variant_used": "ai_ml",
        },
    )
    assert patched.status_code == 200
    body = patched.json()
    assert body["referral_status"] == "messaged"
    assert body["referral_contact"] == "Jane Doe (HKU '21)"
    assert body["cv_variant_used"] == "ai_ml"

    bad_ref = client.patch(f"/api/jobs/{job_id}", json={"referral_status": "bogus"})
    assert bad_ref.status_code == 400

    # List CV variants endpoint
    cv_res = client.get("/api/cv/variants")
    assert cv_res.status_code == 200
    assert len(cv_res.json()["variants"]) == 4

    # Bookmarklet includes Big 4 quick-launch links
    bm = client.get("/api/bookmarklet").json()
    assert len(bm["big4_links"]) == 4
    assert any("KPMG" in item["firm"] for item in bm["big4_links"])

    # Legacy DB auto-migrates cv_variant_used, referral_status, referral_contact
    legacy_db = tmp_path / "legacy_conv.db"
    with sqlite3.connect(legacy_db) as conn:
        conn.executescript(
            """
            CREATE TABLE fetch_runs (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                started_at TEXT NOT NULL,
                completed_at TEXT,
                trigger_type TEXT NOT NULL,
                sources_json TEXT NOT NULL,
                status TEXT NOT NULL,
                summary_json TEXT NOT NULL DEFAULT '{}',
                is_demo INTEGER NOT NULL DEFAULT 0
            );
            CREATE TABLE canonical_jobs (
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
                is_demo INTEGER NOT NULL DEFAULT 0
            );
            """
        )
    migrated = Database(legacy_db)
    with migrated.connect() as conn:
        cols = {str(r["name"]) for r in conn.execute("PRAGMA table_info(canonical_jobs)").fetchall()}
    assert {"cv_variant_used", "referral_status", "referral_contact"} <= cols
