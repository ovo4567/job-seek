"""Load, validate, scaffold, and save config/candidate.md."""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any

import yaml

from jobseek.apply.models import (
    CandidateDocument,
    CandidateFrontmatter,
    CandidateValidationReport,
)
from jobseek.config import ProfileConfig

_FRONTMATTER_RE = re.compile(
    r"\A\ufeff?\s*---\r?\n(.*?)\r?\n---(?:\r?\n|\Z)(.*)\Z",
    re.DOTALL,
)


def is_placeholder_value(value: str) -> bool:
    """Return True if a field value is empty or still contains a template TODO marker."""
    cleaned = (value or "").strip()
    if not cleaned:
        return True
    upper = cleaned.upper()
    return "TODO" in upper or cleaned in {"example@example.com", "https://www.linkedin.com/in/TODO"}


def build_default_candidate_markdown(profile: ProfileConfig | None = None) -> str:
    """Build the initial candidate.md template grounded in config/profile.yaml."""
    full_name = profile.candidate.name if profile else "Wong Chi Ho Alex"
    parts = full_name.split()
    last_name = parts[0] if len(parts) > 1 else full_name
    first_name = " ".join(parts[1:]) if len(parts) > 1 else full_name
    headline = (
        profile.candidate.headline
        if profile and profile.candidate.headline
        else "HKU BSc Decision Analytics | Data Science, AI/LLM Engineering & Analytics Consulting"
    )
    highlights = (
        profile.candidate.resume_highlights
        if profile and profile.candidate.resume_highlights
        else [
            (
                "DBS Bank Data Science Intern: LLM-powered KYC onboarding workflow in Dify "
                "+ Python validation + governance testing"
            ),
            (
                "QBE Claims Data Analytics Intern: SQL/Python ETL pipelines, Tableau dashboards, "
                "$200K leakage found, LLM competitor-intelligence agent"
            ),
            (
                "HK Express Digital Transformation Intern: UiPath RPA (300+ hrs saved), "
                "Python/SQL ROI automation backlog"
            ),
            (
                "HKU Decision Analytics BSc + IEEE-CIS MLOps (LightGBM, MLflow, FastAPI, Docker, "
                "Prefect, Evidently) + GAIA ReAct Agent"
            ),
        ]
    )
    highlights_bullets = "\n".join(f"- {item}" for item in highlights)

    return f"""---
full_name: "{full_name}"
first_name: "{first_name}"
last_name: "{last_name}"
preferred_name: "Alex Wong"
email: "TODO_YOUR_EMAIL@example.com"
phone_country_code: "+852"
phone_number: "TODO_YOUR_PHONE"
location_city: "Hong Kong"
location_country: "Hong Kong"
linkedin_url: "https://www.linkedin.com/in/TODO"
github_url: "https://github.com/TODO"
portfolio_url: ""
resume_pdf_path: "config/cv/TODO_Resume.pdf"
cover_letter_pdf_path: ""

# Common HK / ATS Screening Defaults
work_authorization_hk: "Yes - Authorized to work in Hong Kong without sponsorship"
requires_visa_sponsorship: false
years_of_experience: 1
notice_period: "Immediately available"
expected_salary_hkd_monthly: "TODO_e.g._28000"
current_salary_hkd_monthly: ""
willing_to_relocate: false
work_mode_preference: "Hybrid / On-site / Remote"
highest_education: "Bachelor's Degree"
university: "The University of Hong Kong (HKU)"
degree_major: "BSc in Decision Analytics"
graduation_year: "2026"
gpa: ""
languages:
  - "English (Fluent)"
  - "Cantonese (Native)"
  - "Mandarin (Fluent)"
eeo_defaults:
  gender: "Decline to self-identify"
  ethnicity: "Decline to self-identify"
  veteran: "I am not a protected veteran"
  disability: "I do not wish to answer"
extra_answers: {{}}
---

# Candidate Summary
{headline}

# Core Highlights
{highlights_bullets}

# Experience Details
- **DBS Bank — Data Science Intern**: Built an LLM-powered KYC onboarding workflow in Dify with Python validation checks and governance testing across enterprise compliance scenarios.
- **QBE Insurance — Claims Data Analytics Intern**: Built SQL and Python ETL pipelines and Tableau dashboards that uncovered $200K in claims leakage; prototyped an LLM competitor-intelligence agent.
- **HK Express — Digital Transformation Intern**: Delivered UiPath RPA workflows saving 300+ hours and maintained a Python/SQL ROI automation backlog.

# Key Projects & Technical Stack
- **IEEE-CIS MLOps Pipeline**: End-to-end fraud detection pipeline using LightGBM, MLflow, FastAPI, Docker, Prefect, and Evidently.
- **GAIA ReAct Agent**: Tool-using LLM agent with structured reasoning, retrieval, and validation.
- **Core Tech**: Python, SQL, PyTorch, LightGBM, XGBoost, scikit-learn, FastAPI, Docker, Dify, RAG, Tableau, Power BI, BigQuery, UiPath.

# Screening Question Guidance & Tone
- Keep answers concise, concrete, metric-driven, and tailored to the job description.
- Emphasize production data pipelines, measurable business impact, and applied LLM/analytics delivery.
- Never fabricate employers, degrees, certifications, or experience not listed above.
"""


def parse_candidate_markdown(raw_markdown: str, path: str = "") -> CandidateDocument:
    """Parse candidate.md YAML frontmatter and Markdown body.

    Raises ValueError if frontmatter exists but contains invalid YAML.
    """
    text = raw_markdown or ""
    match = _FRONTMATTER_RE.match(text)
    if not match:
        return CandidateDocument(
            path=path,
            frontmatter=CandidateFrontmatter(),
            body_markdown=text.strip(),
            raw_markdown=text,
        )

    yaml_text, body = match.group(1), match.group(2)
    try:
        loaded: Any = yaml.safe_load(yaml_text)
    except yaml.YAMLError as exc:
        raise ValueError(f"Invalid YAML frontmatter in candidate profile: {exc}") from exc

    if loaded is None:
        loaded = {}
    if not isinstance(loaded, dict):
        raise TypeError("Candidate YAML frontmatter must be a mapping (key: value).")

    frontmatter = CandidateFrontmatter.model_validate(loaded)
    return CandidateDocument(
        path=path,
        frontmatter=frontmatter,
        body_markdown=body.strip(),
        raw_markdown=text,
    )


def load_candidate(path: Path) -> CandidateDocument:
    """Read and parse candidate.md from disk (returns empty document if missing)."""
    resolved = Path(path)
    if not resolved.exists():
        return CandidateDocument(path=str(resolved))
    raw = resolved.read_text(encoding="utf-8")
    return parse_candidate_markdown(raw, path=str(resolved))


def validate_candidate(
    doc: CandidateDocument | None,
    path: Path,
) -> CandidateValidationReport:
    """Check whether candidate.md exists and flag missing or placeholder fields."""
    resolved = Path(path)
    if not resolved.exists() or doc is None:
        return CandidateValidationReport(
            exists=False,
            ready=False,
            warnings=[
                f"Candidate file not found at {resolved}. Run 'jobseek init-candidate' or edit Candidate Profile."
            ],
            resume_exists=False,
        )

    fm = doc.frontmatter
    warnings: list[str] = []

    if is_placeholder_value(fm.full_name):
        warnings.append("full_name is missing or placeholder.")
    if is_placeholder_value(fm.email):
        warnings.append("email is still a placeholder — update before applying.")
    if is_placeholder_value(fm.phone_number):
        warnings.append("phone_number is still a placeholder — update before applying.")
    if is_placeholder_value(fm.linkedin_url):
        warnings.append("linkedin_url is still a placeholder.")
    if is_placeholder_value(fm.expected_salary_hkd_monthly):
        warnings.append("expected_salary_hkd_monthly is placeholder — custom salary fields will pause for human input.")

    resume_exists = False
    if is_placeholder_value(fm.resume_pdf_path):
        warnings.append("resume_pdf_path is not set — resume file uploads will need manual selection.")
    else:
        resume_file = Path(fm.resume_pdf_path).expanduser()
        if resume_file.is_file():
            resume_exists = True
        else:
            warnings.append(f"resume_pdf_path does not exist on disk: {resume_file}")

    ready = (
        not is_placeholder_value(fm.full_name)
        and not is_placeholder_value(fm.email)
    )
    return CandidateValidationReport(
        exists=True,
        ready=ready,
        warnings=warnings,
        resume_exists=resume_exists,
        frontmatter=fm,
    )


def save_candidate_raw(path: Path, raw_markdown: str) -> CandidateValidationReport:
    """Validate YAML frontmatter and write candidate.md safely."""
    resolved = Path(path)
    doc = parse_candidate_markdown(raw_markdown, path=str(resolved))
    resolved.parent.mkdir(parents=True, exist_ok=True)
    resolved.write_text(raw_markdown, encoding="utf-8")
    return validate_candidate(doc, resolved)


def scaffold_candidate_file(
    path: Path,
    profile: ProfileConfig | None = None,
    *,
    force: bool = False,
) -> Path:
    """Create candidate.md from profile.yaml if absent (or when force=True)."""
    resolved = Path(path)
    if resolved.exists() and not force:
        return resolved
    resolved.parent.mkdir(parents=True, exist_ok=True)
    resolved.write_text(build_default_candidate_markdown(profile), encoding="utf-8")
    return resolved
