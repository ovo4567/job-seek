"""Tests for candidate.md parsing, validation, scaffolding, and saving."""

from __future__ import annotations

from pathlib import Path

import pytest

from jobseek.apply.candidate import (
    load_candidate,
    parse_candidate_markdown,
    save_candidate_raw,
    scaffold_candidate_file,
    validate_candidate,
)
from jobseek.config import ProfileConfig


def test_parse_candidate_markdown_with_body_horizontal_rules() -> None:
    raw = """---
full_name: "Wong Chi Ho Alex"
email: "alex@example.com"
phone_number: "91234567"
graduation_year: 2026
requires_visa_sponsorship: false
custom_hk_id_ready: "Yes"
---

# Summary
Data scientist & AI engineer.

---

# Experience
- DBS Bank
"""
    doc = parse_candidate_markdown(raw)
    assert doc.frontmatter.full_name == "Wong Chi Ho Alex"
    assert doc.frontmatter.email == "alex@example.com"
    assert doc.frontmatter.graduation_year == "2026"
    assert doc.frontmatter.requires_visa_sponsorship is False
    assert doc.frontmatter.extra_answers["custom_hk_id_ready"] == "Yes"
    assert "---" in doc.body_markdown
    assert "DBS Bank" in doc.body_markdown


def test_validate_candidate_warnings_and_ready_state(tmp_path: Path) -> None:
    cand_path = tmp_path / "candidate.md"
    missing_report = validate_candidate(None, cand_path)
    assert missing_report.exists is False
    assert missing_report.ready is False
    assert missing_report.warnings

    scaffold_candidate_file(cand_path, ProfileConfig())
    doc = load_candidate(cand_path)
    placeholder_report = validate_candidate(doc, cand_path)
    assert placeholder_report.exists is True
    assert placeholder_report.ready is False  # email is TODO
    assert any("email" in w for w in placeholder_report.warnings)

    resume = tmp_path / "resume.pdf"
    resume.write_bytes(b"%PDF-1.4 test")
    valid_md = f"""---
full_name: "Alex Wong"
email: "alex@hku.hk"
phone_number: "91234567"
linkedin_url: "https://linkedin.com/in/alex"
expected_salary_hkd_monthly: "28000"
resume_pdf_path: "{resume}"
---

# Summary
Ready!
"""
    saved_report = save_candidate_raw(cand_path, valid_md)
    assert saved_report.ready is True
    assert saved_report.resume_exists is True
    assert saved_report.warnings == []


def test_save_candidate_rejects_malformed_yaml(tmp_path: Path) -> None:
    cand_path = tmp_path / "candidate.md"
    bad_md = "---\nfull_name: [unclosed\n---\n\n# Body\n"
    with pytest.raises(ValueError, match="Invalid YAML frontmatter"):
        save_candidate_raw(cand_path, bad_md)
    assert not cand_path.exists()
