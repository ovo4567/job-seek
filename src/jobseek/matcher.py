"""Track classification, HK noise filtering, CV fit scoring, and optional LLM analysis."""

from __future__ import annotations

import json
import re
from datetime import datetime
from typing import Any

import httpx

from jobseek.config import AppSettings, ProfileConfig
from jobseek.models import CanonicalJobOut, ScoreBreakdown
from jobseek.normalize import normalize_company

_TRACK_PATTERNS: dict[str, list[str]] = {
    "AI / ML": [
        "ai engineer",
        "genai",
        "gen ai",
        "generative ai",
        "llm",
        "large language model",
        "machine learning",
        "mlops",
        "ml engineer",
        "nlp",
        "deep learning",
        "computer vision",
        "agentic",
        "ai agent",
        "rag",
        "prompt engineer",
        "artificial intelligence",
        "dify",
    ],
    "Data": [
        "data scientist",
        "data science",
        "decision analytics",
        "quantitative",
        "quant analyst",
        "data engineer",
        "analytics engineer",
        "statistical model",
        "predictive model",
        "big data",
        "etl",
        "elt",
        "data platform",
    ],
    "Consultant": [
        "consultant",
        "advisory",
        "digital transformation",
        "management consulting",
        "technology consulting",
        "analytics consulting",
        "solutions consultant",
        "transformation",
    ],
    "Analyst": [
        "data analyst",
        "business analyst",
        "bi analyst",
        "business intelligence",
        "risk analyst",
        "credit analyst",
        "product analyst",
        "operations analyst",
        "insights analyst",
        "strategy analyst",
        "reporting analyst",
        "analyst",
    ],
}

_STRETCH_SKILLS = [
    "spark",
    "pyspark",
    "kafka",
    "airflow",
    "dbt",
    "snowflake",
    "databricks",
    "kubernetes",
    "terraform",
    "aws",
    "scala",
    "java",
    "c++",
    "go",
    "looker",
    "qlik",
    "sas",
    "rust",
]

_HK_LOCATION_TOKENS = (
    "hong kong",
    "hk",
    "central",
    "admiralty",
    "wanchai",
    "wan chai",
    "causeway bay",
    "quarry bay",
    "taikoo",
    "tsim sha tsui",
    "kowloon",
    "kwun tong",
    "sha tin",
    "science park",
    "cyberport",
    "airport",
    "tung chung",
    "remote",
    "hybrid",
)

_NON_HK_CITIES = (
    "singapore",
    "tokyo",
    "seoul",
    "london",
    "new york",
    "san francisco",
    "sydney",
    "melbourne",
    "shenzhen",
    "shanghai",
    "beijing",
    "taipei",
    "bangkok",
    "kuala lumpur",
    "manila",
    "jakarta",
    "dubai",
)


def _contains_term(text_lower: str, term: str) -> bool:
    """Match a keyword/skill with safe boundaries for short or symbolic tokens."""
    t = term.strip().lower()
    if not t:
        return False
    # Special handling for 1-char skill like "R"
    if t == "r":
        return bool(re.search(r"(?<![a-z0-9_])r(?![a-z0-9_+#])", text_lower))
    escaped = re.escape(t)
    # Use custom word boundaries that tolerate slashes/dots/plus like ci/cd, c++, sr.
    left = r"(?<![a-z0-9])" if t[0].isalnum() else ""
    right = r"(?![a-z0-9])" if t[-1].isalnum() else ""
    return bool(re.search(f"{left}{escaped}{right}", text_lower))


class JobMatcher:
    """Evaluates jobs against Alex's profile config for track, noise, freshness, and CV fit."""

    def __init__(self, profile: ProfileConfig) -> None:
        self.profile = profile

    def evaluate(
        self,
        *,
        title: str,
        company: str,
        location: str,
        description: str,
        min_yoe: float | None,
        max_yoe: float | None,
        posted_at: datetime | None,
        query_track_hint: str,
        muted_companies: set[str],
        now: datetime,
    ) -> dict[str, Any]:
        title_lower = (title or "").lower()
        desc_lower = (description or "").lower()
        combined_lower = f"{title_lower}\n{desc_lower}"
        norm_comp = normalize_company(company)

        primary_track, tracks = self.classify_tracks(title_lower, desc_lower, query_track_hint)
        is_noise, noise_reason = self._check_noise(
            title_lower=title_lower,
            location_lower=(location or "").lower(),
            norm_comp=norm_comp,
            min_yoe=min_yoe,
            muted_companies=muted_companies,
        )

        is_stale = False
        age_days: float | None = None
        if posted_at is not None:
            age_days = max(0.0, (now - posted_at).total_seconds() / 86400.0)
            # Date-only timestamps (e.g. LinkedIn 2026-11-30T00:00:00) sit at local midnight;
            # compare by calendar days so "7 days ago" stays within a 7-day window until day 8.
            is_midnight = posted_at.hour == 0 and posted_at.minute == 0 and posted_at.second == 0
            effective_age = (now.date() - posted_at.date()).days if is_midnight else age_days
            if effective_age > self.profile.search.max_age_days:
                is_stale = True
                if not noise_reason:
                    noise_reason = f"Stale: posted {int(effective_age)}d ago (> {self.profile.search.max_age_days}d)"

        matched_skills: list[str] = []
        skill_points = 0

        high_hits = 0
        for skill in self.profile.skills.core_high:
            if _contains_term(combined_lower, skill):
                matched_skills.append(skill)
                high_hits += 1
        skill_points += min(48, high_hits * 7)

        med_hits = 0
        for skill in self.profile.skills.core_medium:
            if _contains_term(combined_lower, skill):
                if skill not in matched_skills:
                    matched_skills.append(skill)
                med_hits += 1
        skill_points += min(22, med_hits * 4)

        domain_hits = 0
        for kw in self.profile.skills.consulting_domain:
            if _contains_term(combined_lower, kw):
                if kw not in matched_skills:
                    matched_skills.append(kw)
                domain_hits += 1
        domain_points = min(10, domain_hits * 2)

        missing_skills = [
            sk
            for sk in _STRETCH_SKILLS
            if _contains_term(combined_lower, sk) and sk not in matched_skills
        ]

        reasons: list[str] = []
        if matched_skills:
            reasons.append(f"Matches {len(matched_skills)} CV skills ({', '.join(matched_skills[:5])})")

        preferred = set(self.profile.candidate.preferred_tracks)
        track_points = 10 if primary_track in preferred else (5 if any(t in preferred for t in tracks) else 0)
        if track_points:
            reasons.append(f"Target track: {primary_track}")

        seniority_points = 0
        penalty_points = 0
        target_yoe = self.profile.candidate.target_max_yoe
        if min_yoe is not None:
            if min_yoe <= target_yoe:
                seniority_points = 8
                reasons.append(f"YOE fit ({min_yoe:g}+ yrs <= {target_yoe:g} yr target)")
            elif min_yoe <= self.profile.filters.max_yoe_allowed:
                seniority_points = 3
            else:
                penalty_points += 20
                reasons.append(f"Stretch YOE ({min_yoe:g}+ yrs)")
        else:
            seniority_points = 4

        freshness_points = 0
        if age_days is not None:
            if age_days <= 2.0:
                freshness_points = 5
                reasons.append("Fresh (<48h)")
            elif age_days <= 7.0:
                freshness_points = 2

        if is_noise and noise_reason:
            penalty_points += 25
            reasons.append(noise_reason)

        raw_total = skill_points + track_points + seniority_points + domain_points + freshness_points - penalty_points
        total = max(0, min(100, raw_total))

        breakdown = ScoreBreakdown(
            skill_points=skill_points,
            track_points=track_points,
            seniority_points=seniority_points,
            domain_points=domain_points,
            freshness_points=freshness_points,
            penalty_points=penalty_points,
            total=total,
            reasons=reasons,
        )

        return {
            "primary_track": primary_track,
            "tracks": tracks,
            "fit_score": total,
            "score_breakdown": breakdown,
            "matched_skills": matched_skills,
            "missing_skills": missing_skills,
            "is_noise": is_noise,
            "noise_reason": noise_reason,
            "is_stale": is_stale,
        }

    def classify_tracks(
        self,
        title_lower: str,
        desc_lower: str,
        query_track_hint: str,
    ) -> tuple[str, list[str]]:
        """Assign primary and secondary tracks across Data, AI / ML, Consultant, Analyst."""
        scores: dict[str, int] = {k: 0 for k in _TRACK_PATTERNS}
        for track, terms in _TRACK_PATTERNS.items():
            for term in terms:
                if _contains_term(title_lower, term):
                    scores[track] += 5
                elif _contains_term(desc_lower, term):
                    scores[track] += 1

        if query_track_hint in scores:
            scores[query_track_hint] += 2

        ranked = sorted(scores.items(), key=lambda kv: kv[1], reverse=True)
        matched_tracks = [t for t, sc in ranked if sc >= 4]
        if not matched_tracks:
            fallback = query_track_hint if query_track_hint in scores else "Other"
            return fallback, [fallback]
        return matched_tracks[0], matched_tracks

    def _check_noise(
        self,
        *,
        title_lower: str,
        location_lower: str,
        norm_comp: str,
        min_yoe: float | None,
        muted_companies: set[str],
    ) -> tuple[bool, str]:
        if norm_comp and norm_comp in muted_companies:
            return True, "Muted company"

        filters = self.profile.filters
        if filters.hide_noise_roles:
            for kw in filters.noise_title_keywords:
                if _contains_term(title_lower, kw):
                    return True, f"Noise title: '{kw}'"

        if filters.hide_senior_roles:
            for kw in filters.senior_title_keywords:
                if _contains_term(title_lower, kw):
                    return True, f"Seniority title: '{kw.strip()}'"
            if min_yoe is not None and min_yoe > filters.max_yoe_allowed:
                return True, f"Seniority: requires {min_yoe:g}+ yrs (max {filters.max_yoe_allowed:g})"

        if filters.require_hk_or_remote and location_lower:
            has_hk = any(tok in location_lower for tok in _HK_LOCATION_TOKENS)
            has_non_hk = any(city in location_lower for city in _NON_HK_CITIES)
            if has_non_hk and not has_hk:
                return True, f"Non-HK location: '{location_lower}'"

        return False, ""


async def analyze_job_with_llm(
    job: CanonicalJobOut,
    profile: ProfileConfig,
    settings: AppSettings,
) -> dict[str, Any]:
    """Run optional OpenAI-compatible LLM fit evaluation for a single job."""
    if not settings.llm_api_key:
        raise RuntimeError(
            "JOBSEEK_LLM_API_KEY is not configured. Add it to .env to enable LLM deep summaries."
        )

    highlights = "\n".join(f"- {h}" for h in profile.candidate.resume_highlights)
    prompt = f"""Evaluate this Hong Kong job posting against the candidate profile and return STRICT JSON only.

Candidate: {profile.candidate.name}
Headline: {profile.candidate.headline}
Target max YOE: {profile.candidate.target_max_yoe}
Highlights:
{highlights}

Job Title: {job.title}
Company: {job.company}
Location: {job.location}
Salary: {job.salary_text or 'Not specified'}
Description:
{job.description_text[:4500]}

Return JSON with keys:
- "fit_verdict": one of "Strong Fit", "Good Fit", "Stretch", "Skip"
- "why_it_fits": array of 3 concise bullet strings linking candidate projects/internships to this role
- "cv_angle": 1 sentence advising what to emphasize on the CV/cover note
- "gaps": array of missing skills or experience warnings
- "languages": string summarizing language requirements
"""

    endpoint = f"{settings.llm_base_url.rstrip('/')}/chat/completions"
    async with httpx.AsyncClient(timeout=httpx.Timeout(30.0)) as client:
        resp = await client.post(
            endpoint,
            headers={
                "Authorization": f"Bearer {settings.llm_api_key}",
                "Content-Type": "application/json",
            },
            json={
                "model": settings.llm_model,
                "temperature": 0.2,
                "response_format": {"type": "json_object"},
                "messages": [
                    {"role": "system", "content": "You are a precise career & technical recruiting analyst."},
                    {"role": "user", "content": prompt},
                ],
            },
        )
        resp.raise_for_status()
        data = resp.json()

    content = data["choices"][0]["message"]["content"]
    parsed = json.loads(content)
    parsed["model"] = settings.llm_model
    return parsed
