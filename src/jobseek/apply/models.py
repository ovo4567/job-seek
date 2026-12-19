"""Pydantic data models for candidate profiles parsed from candidate.md."""

from __future__ import annotations

from typing import Any

from pydantic import BaseModel, Field, field_validator, model_validator


def _coerce_str(value: Any) -> str:
    if value is None:
        return ""
    if isinstance(value, bool):
        return "Yes" if value else "No"
    return str(value).strip()


def _coerce_bool(value: Any) -> bool:
    if isinstance(value, bool):
        return value
    if isinstance(value, str):
        return value.strip().lower() in {"true", "yes", "1", "y"}
    return bool(value)


class CandidateFrontmatter(BaseModel):
    """Structured candidate facts parsed from candidate.md YAML frontmatter."""

    full_name: str = ""
    first_name: str = ""
    last_name: str = ""
    preferred_name: str = ""
    email: str = ""
    phone_country_code: str = "+852"
    phone_number: str = ""
    location_city: str = "Hong Kong"
    location_country: str = "Hong Kong"
    linkedin_url: str = ""
    github_url: str = ""
    portfolio_url: str = ""
    resume_pdf_path: str = ""
    cover_letter_pdf_path: str = ""

    work_authorization_hk: str = (
        "Yes - Authorized to work in Hong Kong without sponsorship"
    )
    requires_visa_sponsorship: bool = False
    years_of_experience: float | int = 1
    notice_period: str = "Immediately available"
    expected_salary_hkd_monthly: str = ""
    current_salary_hkd_monthly: str = ""
    willing_to_relocate: bool = False
    work_mode_preference: str = "Hybrid / On-site / Remote"
    highest_education: str = "Bachelor's Degree"
    university: str = "The University of Hong Kong (HKU)"
    degree_major: str = "BSc in Decision Analytics"
    graduation_year: str = "2026"
    gpa: str = ""
    languages: list[str] = Field(
        default_factory=lambda: [
            "English (Fluent)",
            "Cantonese (Native)",
            "Mandarin (Fluent)",
        ]
    )
    eeo_defaults: dict[str, str] = Field(
        default_factory=lambda: {
            "gender": "Decline to self-identify",
            "ethnicity": "Decline to self-identify",
            "veteran": "I am not a protected veteran",
            "disability": "I do not wish to answer",
        }
    )
    extra_answers: dict[str, str] = Field(default_factory=dict)

    @model_validator(mode="before")
    @classmethod
    def _fold_unknown_keys_into_extra(cls, data: Any) -> Any:
        if not isinstance(data, dict):
            return data
        known = set(cls.model_fields.keys())
        cleaned: dict[str, Any] = {}
        extra: dict[str, str] = {}
        raw_extra = data.get("extra_answers")
        if isinstance(raw_extra, dict):
            for k, v in raw_extra.items():
                if v is not None:
                    extra[str(k)] = _coerce_str(v)
        for k, v in data.items():
            if k == "extra_answers":
                continue
            if k in known:
                cleaned[k] = v
            elif v is not None and not isinstance(v, (dict, list)):
                extra[str(k)] = _coerce_str(v)
        cleaned["extra_answers"] = extra
        return cleaned

    @field_validator(
        "full_name",
        "first_name",
        "last_name",
        "preferred_name",
        "email",
        "phone_country_code",
        "phone_number",
        "location_city",
        "location_country",
        "linkedin_url",
        "github_url",
        "portfolio_url",
        "resume_pdf_path",
        "cover_letter_pdf_path",
        "work_authorization_hk",
        "notice_period",
        "expected_salary_hkd_monthly",
        "current_salary_hkd_monthly",
        "work_mode_preference",
        "highest_education",
        "university",
        "degree_major",
        "graduation_year",
        "gpa",
        mode="before",
    )
    @classmethod
    def _normalize_strings(cls, v: Any) -> str:
        return _coerce_str(v)

    @field_validator("requires_visa_sponsorship", "willing_to_relocate", mode="before")
    @classmethod
    def _normalize_bools(cls, v: Any) -> bool:
        return _coerce_bool(v)

    @field_validator("years_of_experience", mode="before")
    @classmethod
    def _normalize_yoe(cls, v: Any) -> float | int:
        if v is None or v == "":
            return 0
        if isinstance(v, (int, float)):
            return v
        try:
            num = float(str(v).strip())
            return int(num) if num.is_integer() else num
        except ValueError:
            return 0

    @field_validator("languages", mode="before")
    @classmethod
    def _normalize_languages(cls, v: Any) -> list[str]:
        if v is None:
            return []
        if isinstance(v, str):
            return [item.strip() for item in v.split(",") if item.strip()]
        if isinstance(v, list):
            return [_coerce_str(item) for item in v if _coerce_str(item)]
        return []

    @field_validator("eeo_defaults", mode="before")
    @classmethod
    def _normalize_eeo(cls, v: Any) -> dict[str, str]:
        if not isinstance(v, dict):
            return {}
        return {str(k): _coerce_str(val) for k, val in v.items() if val is not None}


class CandidateDocument(BaseModel):
    """Parsed candidate.md combining frontmatter and free-form Markdown body."""

    path: str = ""
    frontmatter: CandidateFrontmatter = Field(default_factory=CandidateFrontmatter)
    body_markdown: str = ""
    raw_markdown: str = ""


class CandidateValidationReport(BaseModel):
    """Validation status and actionable warnings for candidate.md."""

    exists: bool = False
    ready: bool = False
    warnings: list[str] = Field(default_factory=list)
    resume_exists: bool = False
    frontmatter: CandidateFrontmatter = Field(default_factory=CandidateFrontmatter)
