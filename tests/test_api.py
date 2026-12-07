"""End-to-end FastAPI endpoint tests for JobSeek."""

from __future__ import annotations

import shutil
from pathlib import Path

from fastapi.testclient import TestClient

from jobseek.api import create_app
from jobseek.config import AppSettings, default_project_root


def _make_test_client(tmp_path: Path) -> TestClient:
    profile_copy = tmp_path / "profile.yaml"
    shutil.copy(default_project_root() / "config" / "profile.yaml", profile_copy)
    settings = AppSettings(
        project_root=default_project_root(),
        db_path=tmp_path / "jobseek-test.db",
        profile_path=profile_copy,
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
