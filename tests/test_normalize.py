"""Tests for normalization, YOE extraction, and relative date parsing."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

from jobseek.normalize import (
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


def test_normalize_company_strips_hk_legal_suffixes() -> None:
    assert normalize_company("DBS Bank (Hong Kong) Limited") == "dbs bank"
    assert normalize_company("ZA Bank Ltd.") == "za bank"
    assert normalize_company("QBE Hongkong & Shanghai Insurance Ltd") == "qbe hongkong and shanghai insurance"


def test_normalize_title_preserves_seniority_while_stripping_tags() -> None:
    assert normalize_title("Data Analyst (2-Year Contract) - Fresh Grad Welcome") == "data analyst"
    assert normalize_title("Senior Data Scientist [HK]") == "senior data scientist"
    assert normalize_title("Junior AI / LLM Engineer (Python, RAG)") == "junior ai llm engineer python rag"


def test_extract_yoe_ranges_single_and_fresh_grad() -> None:
    assert extract_yoe("Data Analyst", "Requires 1-3 years of relevant experience") == (1.0, 3.0)
    assert extract_yoe("ML Engineer", "Minimum 5+ years experience in Python") == (5.0, None)
    assert extract_yoe("Graduate Analyst", "Fresh graduates are welcome to apply!") == (0.0, 1.0)
    assert extract_yoe("Management Trainee (2027)", "") == (0.0, 1.0)
    assert extract_yoe("IT Graduate Trainee Programme", "") == (0.0, 1.0)
    assert extract_yoe("AI Engineer", "Build RAG pipelines with Python") == (None, None)


def test_parse_posted_datetime_formats() -> None:
    ref = datetime(2026, 12, 7, 12, 0, tzinfo=UTC)
    assert parse_posted_datetime("Just posted", now=ref) == ref
    assert parse_posted_datetime("3 days ago", now=ref) == ref - timedelta(days=3)
    assert parse_posted_datetime("2d", now=ref) == ref - timedelta(days=2)
    assert parse_posted_datetime("12 hours ago", now=ref) == ref - timedelta(hours=12)
    assert parse_posted_datetime("a day ago", now=ref) == ref - timedelta(days=1)
    assert parse_posted_datetime("an hour ago", now=ref) == ref - timedelta(hours=1)
    parsed_hk = parse_posted_datetime("05 Dec 2026", now=ref)
    assert parsed_hk is not None and parsed_hk.year == 2026 and parsed_hk.month == 12 and parsed_hk.day == 5
    parsed_ey = parse_posted_datetime("Tue Dec 08 02:00:00 UTC 2026", now=ref)
    assert parsed_ey is not None and parsed_ey.year == 2026 and parsed_ey.month == 12 and parsed_ey.day == 8


def test_html_work_mode_and_similarity() -> None:
    clean = html_to_clean_text("<p>Hello <b>World</b></p><ul><li>Python</li><li>SQL</li></ul>")
    assert "Hello World" in clean
    assert "Python" in clean
    assert detect_work_mode("Hybrid working arrangement in Quarry Bay") == "Hybrid"
    assert detect_employment_type("Data Analyst (12-Month Contract)", "") == "Contract"
    assert text_similarity("Data Scientist GenAI", "Data Scientist - GenAI") > 0.85
    h1 = compute_content_hash("Data Analyst", "DBS Bank", "HK", "30k", "SQL and Python")
    h2 = compute_content_hash("Data Analyst", "DBS Bank (Hong Kong) Limited", "HK", "30k", "SQL and Python")
    assert h1 == h2


def test_clean_title_display_strips_glued_new_suffix() -> None:
    assert clean_title_display("Test Development Engineer Intern - Trading EngineNew") == (
        "Test Development Engineer Intern - Trading Engine"
    )
    assert clean_title_display("Operations LeadNew") == "Operations Lead"
    assert clean_title_display("Data Analyst (GenAI)New") == "Data Analyst (GenAI)"
    assert clean_title_display("New Business Analyst") == "New Business Analyst"
    assert clean_title_display("Property Consultant (New Launch)") == "Property Consultant (New Launch)"
    assert clean_title_display("<strong>Management</strong> <strong>Trainee</strong>") == "Management Trainee"
