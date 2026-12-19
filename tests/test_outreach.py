"""Tests for warm-path LinkedIn People search links and referral outreach drafts."""

from __future__ import annotations

from jobseek.config import default_project_root, load_profile
from jobseek.models import CanonicalJobOut
from jobseek.outreach import build_warm_paths, clean_company_for_search


def _sample_job(*, company: str, is_agency: bool = False) -> CanonicalJobOut:
    return CanonicalJobOut(
        id=1,
        canonical_key=f"{company.lower()}::ai engineer",
        title="AI / LLM Engineer",
        normalized_title="ai llm engineer",
        company=company,
        normalized_company=company.lower(),
        location="Hong Kong",
        primary_track="AI / ML",
        tracks=["AI / ML"],
        first_seen_at="2026-12-17T08:00:00+00:00",
        last_seen_at="2026-12-17T08:00:00+00:00",
        diff_status="NEW",
        matched_skills=["python", "llm", "dify"],
        is_agency=is_agency,
        agency_reason="Agency company: 'michael page'" if is_agency else "",
    )


def test_clean_company_for_search() -> None:
    assert clean_company_for_search("Bank of China (Hong Kong) Limited") == "Bank of China"
    assert clean_company_for_search("DBS Bank (Hong Kong) Ltd.") == "DBS Bank"
    assert clean_company_for_search("CL Technical Services Co., Ltd.") == "CL Technical Services"


def test_build_warm_paths_links_and_skips_matching_past_employer() -> None:
    profile = load_profile(default_project_root() / "config" / "profile.yaml")

    za = build_warm_paths(_sample_job(company="ZA Bank Limited"), profile)
    assert za["company_query"] == "ZA Bank"
    assert za["agency_note"] == ""
    labels = [lnk["label"] for lnk in za["links"]]
    assert any("HKU Alumni @ ZA Bank" in lbl for lbl in labels)
    assert any("Ex-DBS Bank @ ZA Bank" in lbl for lbl in labels)
    assert any("Ex-QBE @ ZA Bank" in lbl for lbl in labels)
    assert any("Team / Recruiter @ ZA Bank" in lbl for lbl in labels)
    assert all("linkedin.com/search/results/people/" in lnk["url"] for lnk in za["links"])
    assert "ZA Bank" in za["drafts"]["alumni"]
    assert "AI / LLM Engineer" in za["drafts"]["direct"]
    assert "python, llm, dify" in za["drafts"]["alumni"]

    # When targeting DBS Bank itself, Ex-DBS Bank link is skipped
    dbs = build_warm_paths(_sample_job(company="DBS Bank (Hong Kong)"), profile)
    dbs_labels = [lnk["label"] for lnk in dbs["links"]]
    assert not any("Ex-DBS Bank" in lbl for lbl in dbs_labels)
    assert any("HKU Alumni @ DBS Bank" in lbl for lbl in dbs_labels)

    # Agency job includes advisory note
    agency = build_warm_paths(_sample_job(company="Michael Page", is_agency=True), profile)
    assert "recruitment agency" in agency["agency_note"]
