"""Warm-path LinkedIn People search links and grounded referral outreach drafts."""

from __future__ import annotations

import re
from typing import Any
from urllib.parse import quote_plus

from jobseek.config import ProfileConfig
from jobseek.models import CanonicalJobOut
from jobseek.normalize import normalize_company

_PAREN_OR_BRACKET_RE = re.compile(r"\s*[\(\[][^)\]]*[\)\]]")
_CJK_SUFFIX_RE = re.compile(r"[\u4e00-\u9fff（）\(\)]+")
_LEGAL_CLEAN_RE = re.compile(
    r",?\s*\b(?:hong kong branch|hong kong|limited|ltd\.?|inc\.?|incorporated|"
    r"corp\.?|corporation|llc|llp|plc|pte\.?|gmbh|co\.?)\b\.?",
    re.IGNORECASE,
)

_TRACK_SEARCH_TERM = {
    "AI / ML": "AI",
    "Data": "Data",
    "Analyst": "Analytics",
    "Consultant": "Consulting",
    "Graduate / MT": "Graduate",
}


def clean_company_for_search(company: str) -> str:
    """Strip legal suffixes and parenthetical noise while keeping readable casing."""
    text = (company or "").strip()
    if not text:
        return ""
    text = _PAREN_OR_BRACKET_RE.sub(" ", text)
    text = _CJK_SUFFIX_RE.sub(" ", text)
    # Strip trailing legal/branch tokens repeatedly in case of 'Co., Ltd.' or 'Hong Kong Limited'
    prev = None
    while prev != text:
        prev = text
        text = _LEGAL_CLEAN_RE.sub(" ", text)
        text = re.sub(r"[,\s]+$", "", text).strip()
    return " ".join(text.split()).strip()


def build_linkedin_people_search_url(keywords: str) -> str:
    """Construct a LinkedIn People search URL for a keyword expression."""
    return f"https://www.linkedin.com/search/results/people/?keywords={quote_plus(keywords.strip())}"


def build_warm_paths(job: CanonicalJobOut, profile: ProfileConfig) -> dict[str, Any]:
    """Build 1-click HKU / past-employer warm-path links and grounded outreach drafts."""
    company_query = clean_company_for_search(job.company) or job.company.strip()
    target_norm = normalize_company(company_query or job.company)
    outreach = profile.outreach

    links: list[dict[str, str]] = []
    if company_query:
        for school in outreach.alumni_schools:
            school_clean = school.strip()
            if not school_clean:
                continue
            short_school = "HKU" if "hong kong" in school_clean.lower() and "university" in school_clean.lower() else school_clean
            links.append(
                {
                    "label": f"{short_school} Alumni @ {company_query}",
                    "category": "alumni",
                    "url": build_linkedin_people_search_url(f'"{company_query}" "{school_clean}"'),
                }
            )
            links.append(
                {
                    "label": f"{short_school} Data/AI @ {company_query}",
                    "category": "alumni_domain",
                    "url": build_linkedin_people_search_url(
                        f'"{company_query}" "{short_school}" (Data OR AI OR Analytics)'
                    ),
                }
            )

        for emp in outreach.past_employers:
            emp_clean = emp.strip()
            if not emp_clean:
                continue
            emp_norm = normalize_company(emp_clean)
            if emp_norm and (emp_norm == target_norm or emp_norm in target_norm or target_norm in emp_norm):
                continue
            links.append(
                {
                    "label": f"Ex-{emp_clean} @ {company_query}",
                    "category": "past_employer",
                    "url": build_linkedin_people_search_url(f'"{company_query}" "{emp_clean}"'),
                }
            )

        track_term = _TRACK_SEARCH_TERM.get(job.primary_track, "Data")
        links.append(
            {
                "label": f"Team / Recruiter @ {company_query}",
                "category": "recruiter",
                "url": build_linkedin_people_search_url(
                    f'"{company_query}" ("{track_term}" OR "Talent Acquisition" OR "Recruiter") "Hong Kong"'
                ),
            }
        )

    skills_snippet = ", ".join(job.matched_skills[:3]) if job.matched_skills else "Python, SQL, and applied AI"
    headline = profile.candidate.headline.strip() or "HKU BSc Decision Analytics graduate"
    school_anchor = (
        "HKU"
        if any("hong kong" in s.lower() for s in outreach.alumni_schools)
        else (outreach.alumni_schools[0] if outreach.alumni_schools else "university")
    )

    alumni_draft = (
        f"Hi [Name], fellow {school_anchor} alum here ({headline}). "
        f"I recently came across the {job.title} opening at {company_query} and noticed my background in {skills_snippet} "
        f"from DBS Bank, QBE, and HK Express aligns closely with what the team is looking for. "
        f"Would you be open to sharing any quick advice on the team or passing along a referral?"
    )
    direct_draft = (
        f"Hi [Name], I just applied for the {job.title} role at {company_query} and wanted to connect briefly. "
        f"As a {headline}, I have delivered production LLM/KYC workflows at DBS Bank, SQL/Tableau claims analytics at QBE, "
        f"and RPA automation at HK Express using {skills_snippet}. "
        f"Happy to share my CV or discuss how I could contribute to the team."
    )

    agency_note = (
        "This listing is via a recruitment agency — warm-path links target the agency; "
        "identify the end client in the JD before messaging internal alumni."
        if job.is_agency
        else ""
    )

    return {
        "company_query": company_query,
        "is_agency": job.is_agency,
        "agency_note": agency_note,
        "links": links,
        "drafts": {
            "alumni": alumni_draft,
            "direct": direct_draft,
        },
    }
