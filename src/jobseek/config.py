"""Configuration management for JobSeek."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import yaml
from pydantic import BaseModel, Field
from pydantic_settings import BaseSettings, SettingsConfigDict


def default_project_root() -> Path:
    """Resolve the repository root directory."""
    return Path(__file__).resolve().parents[2]


class SearchQueryConfig(BaseModel):
    """Single keyword + track search entry."""

    query: str
    track: str = "Data"


class CandidateProfileConfig(BaseModel):
    """Candidate profile metadata used for scoring and prompts."""

    name: str = "Alex Wong"
    location: str = "Hong Kong"
    headline: str = ""
    target_max_yoe: float = 3.0
    preferred_tracks: list[str] = Field(
        default_factory=lambda: ["Data", "AI / ML", "Consultant", "Analyst"]
    )
    resume_highlights: list[str] = Field(default_factory=list)


class SearchConfig(BaseModel):
    """Search targets and freshness windows."""

    location: str = "Hong Kong"
    max_age_days: int = 7
    sources: list[str] = Field(
        default_factory=lambda: ["jobsdb", "linkedin", "ctgoodjobs", "google_jobs"]
    )
    queries: list[SearchQueryConfig] = Field(default_factory=list)
    max_results_per_query: int = 25
    fetch_details_limit: int = 15


class FilterConfig(BaseModel):
    """Noise, seniority, and diff visibility filters."""

    hide_senior_roles: bool = True
    hide_noise_roles: bool = True
    hide_stale_posts: bool = True
    hide_reposts_in_new_tab: bool = True
    max_yoe_allowed: float = 3.5
    senior_title_keywords: list[str] = Field(default_factory=list)
    noise_title_keywords: list[str] = Field(default_factory=list)
    require_hk_or_remote: bool = True


class SkillBucketsConfig(BaseModel):
    """Weighted candidate skills for deterministic scoring."""

    core_high: list[str] = Field(default_factory=list)
    core_medium: list[str] = Field(default_factory=list)
    consulting_domain: list[str] = Field(default_factory=list)


class ProfileConfig(BaseModel):
    """Complete job-search profile parsed from YAML + runtime overrides."""

    candidate: CandidateProfileConfig = Field(default_factory=CandidateProfileConfig)
    search: SearchConfig = Field(default_factory=SearchConfig)
    filters: FilterConfig = Field(default_factory=FilterConfig)
    skills: SkillBucketsConfig = Field(default_factory=SkillBucketsConfig)


class AppSettings(BaseSettings):
    """Environment-backed runtime settings."""

    model_config = SettingsConfigDict(
        env_file=".env",
        env_prefix="JOBSEEK_",
        extra="ignore",
    )

    project_root: Path = Field(default_factory=default_project_root)
    db_path: Path | None = None
    profile_path: Path | None = None
    host: str = "127.0.0.1"
    port: int = 8000

    # Optional external integrations (strictly user-provided via env/.env)
    llm_api_key: str = ""
    llm_base_url: str = "https://api.openai.com/v1"
    llm_model: str = "gpt-4o-mini"

    telegram_bot_token: str = ""
    telegram_chat_id: str = ""

    imap_host: str = ""
    imap_port: int = 993
    imap_username: str = ""
    imap_password: str = ""
    imap_folder: str = "INBOX"

    # Optional Google Jobs aggregator API keys (SerpAPI or SearchAPI.io)
    serpapi_api_key: str = ""
    searchapi_api_key: str = ""
    google_jobs_provider: str = ""
    google_jobs_gl: str = "hk"
    google_jobs_hl: str = "en"

    @property
    def resolved_db_path(self) -> Path:
        """Return concrete SQLite path inside project data directory."""
        if self.db_path is not None:
            return Path(self.db_path)
        return self.project_root / "data" / "jobseek.db"

    @property
    def resolved_profile_path(self) -> Path:
        """Return concrete profile YAML path."""
        if self.profile_path is not None:
            return Path(self.profile_path)
        return self.project_root / "config" / "profile.yaml"


def load_profile(profile_path: Path) -> ProfileConfig:
    """Load profile configuration from YAML, returning defaults if missing."""
    if not profile_path.exists():
        return ProfileConfig()
    raw: dict[str, Any] = yaml.safe_load(profile_path.read_text(encoding="utf-8")) or {}
    return ProfileConfig.model_validate(raw)


def save_profile(profile_path: Path, profile: ProfileConfig) -> None:
    """Persist profile configuration back to YAML."""
    profile_path.parent.mkdir(parents=True, exist_ok=True)
    data = profile.model_dump(mode="json")
    profile_path.write_text(
        yaml.safe_dump(data, sort_keys=False, allow_unicode=True),
        encoding="utf-8",
    )
