"""Track classification, HK noise filtering, and deterministic CV fit scoring."""

from __future__ import annotations

import re
from datetime import datetime
from typing import Any

from jobseek.config import ProfileConfig
from jobseek.models import ScoreBreakdown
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
    ],
    "Graduate / MT": [
        "graduate trainee",
        "management trainee",
        "graduate program",
        "graduate programme",
        "graduate scheme",
        "management associate",
        "executive trainee",
        "analyst trainee",
        "fresh graduate",
        "new grad",
        "campus hire",
        "rotational program",
        "rotational programme",
        "young talent",
    ],
}

_TITLE_ONLY_TRACK_TERMS: dict[str, tuple[str, ...]] = {
    "AI / ML": ("ai",),
    "Data": ("data",),
    "Analyst": ("analyst",),
    "Graduate / MT": ("graduate", "trainee"),
}

_LANGUAGE_DOMAIN_TERMS = frozenset({"cantonese", "mandarin", "english"})

_ROLE_NOUNS = frozenset(
    {
        "analyst",
        "engineer",
        "programmer",
        "scientist",
        "consultant",
        "developer",
        "specialist",
        "officer",
        "executive",
    }
)

_ENTRY_MID_BAND_WORDS = frozenset(
    {
        "analyst",
        "associate",
        "consultant",
        "staff",
        "junior",
        "engineer",
        "scientist",
        "specialist",
        "officer",
        "assistant",
    }
)

_SENIOR_BAND_BLOCKERS = (
    "senior",
    "sr.",
    "sr",
    "lead",
    "manager",
    "director",
    "vp",
    "head of",
    "principal",
    "chief",
    "partner",
)

_HARD_SENIOR_KEYWORDS = (
    "senior manager",
    "director",
    "vp",
    "vice president",
    "head of",
    "principal",
    "chief",
    "avp",
    "svp",
    "executive director",
    "partner",
)

_DIRECT_CONSULTING_ALLOWLIST = (
    "accenture",
    "deloitte",
    "kpmg",
    "pwc",
    "pricewaterhousecoopers",
    "ey",
    "ernst and young",
    "mckinsey",
    "bcg",
    "boston consulting",
    "bain",
    "protiviti",
    "oliver wyman",
    "kearney",
    "capgemini",
    "ibm",
    "ntt data",
    "automated systems",
)

_BUILTIN_AGENCY_KEYWORDS = (
    "michael page",
    "page personnel",
    "hays",
    "morgan mckinley",
    "ambition",
    "robert half",
    "robert walters",
    "randstad",
    "adecco",
    "manpower",
    "persol",
    "persolkelly",
    "kelly services",
    "teksystems",
    "cl technical services",
    "seamatch",
    "global executive",
    "acton consulting",
    "rise associates",
    "madison pearl",
    "don nelson",
    "infotech services",
    "leadership solutions",
    "pathsight",
    "osmium consulting",
    "recruitfirst",
    "hudson",
    "links international",
    "spring professional",
    "oliver james",
    "selby jennings",
    "korn ferry",
    "heidrick",
    "spencer stuart",
    "egon zehnder",
    "eames consulting",
    "charterhouse",
    "connectedgroup",
    "pinpoint asia",
)

_GENERIC_AGENCY_COMPANY_TERMS = (
    "recruitment",
    "recruiting",
    "recruiter",
    "staffing",
    "headhunt",
    "executive search",
    "talent acquisition",
    "personnel",
    "employment agency",
)

_AGENCY_JD_RE = re.compile(
    r"\b(?:our client(?:\s*,|\s+(?:is|in)\b)|about the client\b|on behalf of our client\b|"
    r"employment agency\b|ea licen[cs]e\b|licen[cs]e no\.?(?=\s|$|\d))",
    re.IGNORECASE,
)

_PAREN_SENIOR_RE = re.compile(r"\(\s*(?:senior|sr\.?|lead)\s*\)", re.IGNORECASE)
_SLASH_OUTSIDE_PARENS_RE = re.compile(r"/(?![^()]*\))")
_ASST_MANAGER_RE = re.compile(r"\b(?:assistant|asst\.?)\b[^/]*\bmanager\b", re.IGNORECASE)
_SEGMENT_TRAILING_SENIOR_RE = re.compile(r"\b(?:senior|sr\.?|lead)\s*$", re.IGNORECASE)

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
        is_agency, agency_reason = self.detect_agency(company, description)
        is_noise, noise_reason = self._check_noise(
            title_lower=title_lower,
            location_lower=(location or "").lower(),
            norm_comp=norm_comp,
            min_yoe=min_yoe,
            muted_companies=muted_companies,
            is_agency=is_agency,
            agency_reason=agency_reason,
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
        title_high_hits = 0
        for skill in self.profile.skills.core_high:
            if _contains_term(combined_lower, skill):
                matched_skills.append(skill)
                high_hits += 1
                if _contains_term(title_lower, skill):
                    title_high_hits += 1
        title_skill_bonus = min(6, title_high_hits * 2)
        skill_points += min(50, min(48, high_hits * 7) + title_skill_bonus)

        med_hits = 0
        for skill in self.profile.skills.core_medium:
            if _contains_term(combined_lower, skill):
                if skill not in matched_skills:
                    matched_skills.append(skill)
                med_hits += 1
        skill_points += min(22, med_hits * 4)

        domain_hits = 0
        lang_hits = 0
        for kw in self.profile.skills.consulting_domain:
            if _contains_term(combined_lower, kw):
                if kw not in matched_skills:
                    matched_skills.append(kw)
                if kw.strip().lower() in _LANGUAGE_DOMAIN_TERMS:
                    lang_hits += 1
                else:
                    domain_hits += 1
        lang_points = min(2, lang_hits)
        domain_points = min(10, domain_hits * 2 + lang_points)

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
            "is_agency": is_agency,
            "agency_reason": agency_reason,
        }

    def quick_enrichment_priority(
        self,
        *,
        title: str,
        company: str,
        description: str,
        posted_at: datetime | None,
        now: datetime,
    ) -> float:
        """Compute lightweight pre-enrichment priority from card title, company, and teaser."""
        title_lower = (title or "").lower()
        desc_lower = (description or "").lower()
        score = 0.0

        for skill in self.profile.skills.core_high:
            if _contains_term(title_lower, skill):
                score += 6.0
            elif _contains_term(desc_lower, skill):
                score += 2.0
        for skill in self.profile.skills.core_medium:
            if _contains_term(title_lower, skill):
                score += 3.0
            elif _contains_term(desc_lower, skill):
                score += 1.0

        primary_track, _ = self.classify_tracks(title_lower, desc_lower, "")
        if primary_track in set(self.profile.candidate.preferred_tracks):
            score += 8.0

        is_agency, _ = self.detect_agency(company, description)
        score += -5.0 if is_agency else 6.0

        if posted_at is not None:
            age_days = max(0.0, (now - posted_at).total_seconds() / 86400.0)
            if age_days <= 2.0:
                score += 5.0
            elif age_days <= 7.0:
                score += 2.0

        return score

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
                    scores[track] += 6
                elif _contains_term(desc_lower, term):
                    scores[track] += 1
            for title_term in _TITLE_ONLY_TRACK_TERMS.get(track, ()):
                if _contains_term(title_lower, title_term):
                    scores[track] += 6

        if query_track_hint in scores:
            scores[query_track_hint] += 2

        ranked = sorted(scores.items(), key=lambda kv: kv[1], reverse=True)
        matched_tracks = [t for t, sc in ranked if sc >= 4]
        if not matched_tracks:
            fallback = query_track_hint if query_track_hint in scores else "Other"
            return fallback, [fallback]
        return matched_tracks[0], matched_tracks

    def detect_agency(self, company: str, description: str) -> tuple[bool, str]:
        """Classify recruitment/staffing agencies vs direct employers."""
        comp_raw_lower = (company or "").lower().strip()
        norm_comp = normalize_company(company)
        if not comp_raw_lower and not norm_comp:
            return False, ""

        for direct_kw in _DIRECT_CONSULTING_ALLOWLIST:
            if _contains_term(norm_comp, direct_kw) or _contains_term(comp_raw_lower, direct_kw):
                return False, ""

        agency_terms = [*_BUILTIN_AGENCY_KEYWORDS, *self.profile.filters.agency_company_keywords]
        for kw in agency_terms:
            cleaned = kw.strip()
            if cleaned and (_contains_term(norm_comp, cleaned) or _contains_term(comp_raw_lower, cleaned)):
                return True, f"Agency company: '{cleaned}'"

        for kw in _GENERIC_AGENCY_COMPANY_TERMS:
            if _contains_term(comp_raw_lower, kw) or _contains_term(norm_comp, kw):
                return True, f"Agency company term: '{kw}'"

        desc_lower = (description or "").lower()
        if desc_lower:
            match = _AGENCY_JD_RE.search(desc_lower)
            if match:
                return True, f"Agency JD cue: '{match.group(0).strip()}'"

        return False, ""

    def _check_noise(
        self,
        *,
        title_lower: str,
        location_lower: str,
        norm_comp: str,
        min_yoe: float | None,
        muted_companies: set[str],
        is_agency: bool = False,
        agency_reason: str = "",
    ) -> tuple[bool, str]:
        if norm_comp and norm_comp in muted_companies:
            return True, "Muted company"

        filters = self.profile.filters
        if filters.hide_noise_roles:
            for kw in filters.noise_title_keywords:
                if _contains_term(title_lower, kw):
                    return True, f"Noise title: '{kw}'"

        if filters.hide_senior_roles:
            is_senior_noise, senior_reason = self._check_seniority_noise(title_lower, min_yoe)
            if is_senior_noise:
                return True, senior_reason

        if filters.hide_agency_roles and is_agency:
            return True, agency_reason or "Agency role"

        if filters.require_hk_or_remote and location_lower:
            has_hk = any(tok in location_lower for tok in _HK_LOCATION_TOKENS)
            has_non_hk = any(city in location_lower for city in _NON_HK_CITIES)
            if has_non_hk and not has_hk:
                return True, f"Non-HK location: '{location_lower}'"

        return False, ""

    def _check_seniority_noise(
        self,
        title_lower: str,
        min_yoe: float | None,
    ) -> tuple[bool, str]:
        filters = self.profile.filters
        if min_yoe is not None and min_yoe > filters.max_yoe_allowed:
            return True, f"Seniority: requires {min_yoe:g}+ yrs (max {filters.max_yoe_allowed:g})"

        effective_title = " ".join(_PAREN_SENIOR_RE.sub(" ", title_lower).split())
        is_dual_level = self._is_dual_level_title(effective_title)
        has_hard_senior = any(
            _contains_term(effective_title, hard_kw) for hard_kw in _HARD_SENIOR_KEYWORDS
        )
        is_assistant_manager = bool(_ASST_MANAGER_RE.search(effective_title)) and not has_hard_senior
        is_multiband_with_junior = (
            self._has_junior_band_with_manager(effective_title) and not has_hard_senior
        )

        for kw in filters.senior_title_keywords:
            kw_clean = kw.strip().lower()
            if not kw_clean:
                continue
            if kw_clean in ("senior", "sr.", "sr") and (
                is_dual_level or (min_yoe is not None and min_yoe <= 2.0)
            ):
                continue
            if kw_clean in ("lead", "team lead", "tech lead") and is_dual_level:
                continue
            if kw_clean == "manager" and (is_assistant_manager or is_multiband_with_junior):
                continue
            if _contains_term(effective_title, kw):
                return True, f"Seniority title: '{kw_clean}'"

        return False, ""

    @staticmethod
    def _has_junior_band_with_manager(effective_title: str) -> bool:
        segments = [seg.strip() for seg in _SLASH_OUTSIDE_PARENS_RE.split(effective_title) if seg.strip()]
        if len(segments) < 2:
            return False
        for seg in segments:
            has_entry_mid = any(_contains_term(seg, word) for word in _ENTRY_MID_BAND_WORDS)
            has_blocker = any(_contains_term(seg, tok) for tok in _SENIOR_BAND_BLOCKERS)
            if has_entry_mid and not has_blocker:
                return True
        return False

    @staticmethod
    def _is_dual_level_title(effective_title: str) -> bool:
        segments = [seg.strip() for seg in _SLASH_OUTSIDE_PARENS_RE.split(effective_title) if seg.strip()]
        if len(segments) < 2:
            return False

        def has_senior_or_lead(seg: str) -> bool:
            return any(_contains_term(seg, tok) for tok in ("senior", "sr.", "sr", "lead"))

        def has_role_noun(seg: str) -> bool:
            return any(_contains_term(seg, noun) for noun in _ROLE_NOUNS)

        for idx in range(len(segments) - 1):
            left_seg = segments[idx]
            right_seg = segments[idx + 1]
            left_has = has_senior_or_lead(left_seg)
            right_has = has_senior_or_lead(right_seg)
            if left_has == right_has:
                continue
            if right_has:
                return True
            if _SEGMENT_TRAILING_SENIOR_RE.search(left_seg) or (
                has_role_noun(left_seg) and has_role_noun(right_seg)
            ):
                return True
        return False
