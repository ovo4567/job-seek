"""Direct company ATS watchlist connector (Greenhouse, Lever, Ashby)."""

from __future__ import annotations

import html
import re
from datetime import UTC, datetime
from typing import Any

import httpx

from jobseek.config import ATSWatchlistEntry, ProfileConfig
from jobseek.connectors.base import (
    BaseConnector,
    FetchOutcome,
    looks_like_anti_bot_or_gate,
    polite_delay,
)
from jobseek.models import RawJobPosting, SourceFetchReport
from jobseek.normalize import html_to_clean_text, parse_posted_datetime

_HK_TOKENS_RE = re.compile(
    r"\b(?:hong\s*kong|hk|central|quarry\s*bay|kowloon|causeway\s*bay|"
    r"admiralty|wan\s*chai|wanchai|taikoo|science\s*park|cyberport|tsim\s*sha\s*tsui|kwun\s*tong)\b",
    re.IGNORECASE,
)

_NON_HK_REGION_RE = re.compile(
    r"\b(?:united states|usa|us|uk|united kingdom|london|dublin|emea|europe|"
    r"germany|berlin|france|paris|netherlands|amsterdam|canada|toronto|vancouver|"
    r"australia|sydney|melbourne|singapore|india|bengaluru|bangalore|mumbai|"
    r"japan|tokyo|seoul|korea|taipei|taiwan|shanghai|beijing|shenzhen|latam|brazil|"
    r"mexico|americas|new york|san francisco|seattle|chicago|austin)\b",
    re.IGNORECASE,
)

_REMOTE_RE = re.compile(r"\bremote\b", re.IGNORECASE)

_CORE_RELEVANCE_TERMS = (
    "data",
    "analyst",
    "analytics",
    "scientist",
    "ai",
    "ml",
    "machine learning",
    "llm",
    "genai",
    "gen ai",
    "nlp",
    "quant",
    "quantitative",
    "consultant",
    "advisory",
    "transformation",
    "automation",
    "bi",
    "business intelligence",
    "decision",
    "risk",
    "mlops",
    "applied scientist",
    "research engineer",
    "graduate",
    "trainee",
    "management trainee",
    "graduate trainee",
    "new grad",
    "campus",
    "rotational",
)


def _contains_word(text_lower: str, term: str) -> bool:
    t = term.strip().lower()
    if not t:
        return False
    escaped = re.escape(t)
    left = r"(?<![a-z0-9])" if t[0].isalnum() else ""
    right = r"(?![a-z0-9])" if t[-1].isalnum() else ""
    return bool(re.search(f"{left}{escaped}{right}", text_lower))


class ATSWatchlistConnector(BaseConnector):
    """Fetch HK-relevant openings directly from company Greenhouse, Lever, and Ashby boards."""

    source_name = "ats_watchlist"

    def __init__(
        self,
        profile: ProfileConfig,
        client: httpx.AsyncClient | None = None,
        known_enriched_ids: set[str] | None = None,
    ) -> None:
        super().__init__(profile, client, known_enriched_ids=known_enriched_ids)

    async def fetch(self) -> FetchOutcome:
        report = SourceFetchReport(source=self.source_name)
        entries = [e for e in self.profile.search.ats_watchlist if e.enabled and e.slug.strip()]
        if not entries:
            report.status = "empty"
            report.message = "No enabled companies configured in ats_watchlist."
            return FetchOutcome(postings=[], report=report, clean_sweep=False)

        postings: list[RawJobPosting] = []
        seen_ids: set[str] = set()
        errors: list[str] = []
        success_count = 0

        owns_client = self._external_client is None
        client = self._external_client or self._build_client()
        try:
            for idx, entry in enumerate(entries):
                if idx > 0:
                    await polite_delay(0.25, 0.55)
                board_posts, err = await self._fetch_entry(client, entry)
                if err:
                    errors.append(err)
                    continue
                success_count += 1
                for post in board_posts:
                    if post.source_job_id in seen_ids:
                        continue
                    seen_ids.add(post.source_job_id)
                    postings.append(post)
        finally:
            if owns_client:
                await client.aclose()

        if success_count == 0 and errors:
            report.status = "error"
            report.message = "; ".join(errors[:4])
            return FetchOutcome(postings=[], report=report, clean_sweep=False)

        if errors:
            report.status = "partial"
            report.message = (
                f"Fetched {len(postings)} HK roles from {success_count}/{len(entries)} boards "
                f"(errors: {'; '.join(errors[:3])})."
            )
        elif not postings:
            report.status = "empty"
            report.message = (
                f"Checked {success_count} ATS boards; 0 matching HK Data/AI/Analytics roles."
            )
        else:
            report.status = "ok"
            report.message = (
                f"Fetched {len(postings)} matching HK roles from {success_count} direct ATS boards."
            )

        return FetchOutcome(
            postings=postings,
            report=report,
            clean_sweep=(success_count == len(entries) and not errors),
        )

    async def _fetch_entry(
        self, client: httpx.AsyncClient, entry: ATSWatchlistEntry
    ) -> tuple[list[RawJobPosting], str | None]:
        platform = entry.platform.strip().lower()
        slug = entry.slug.strip()
        url = self.build_board_url(platform, slug)
        if not url:
            return [], f"{entry.name}: unsupported platform '{entry.platform}'"

        try:
            if platform == "workday":
                resp = await client.post(
                    url,
                    headers={"Accept": "application/json", "Content-Type": "application/json"},
                    json={"appliedFacets": {}, "limit": 20, "offset": 0, "searchText": "Hong Kong"},
                )
            else:
                resp = await client.get(url)
        except httpx.HTTPError as exc:
            return [], f"{entry.name} ({exc.__class__.__name__})"

        gate = looks_like_anti_bot_or_gate(resp.status_code, resp.text)
        if gate:
            return [], f"{entry.name}: {gate} ({resp.status_code})"
        if resp.status_code >= 400:
            return [], f"{entry.name}: HTTP {resp.status_code}"

        try:
            data = resp.json()
        except ValueError:
            return [], f"{entry.name}: invalid JSON"

        if platform == "greenhouse":
            raw_posts = self.parse_greenhouse_json(data, entry.name, slug)
        elif platform == "lever":
            raw_posts = self.parse_lever_json(data, entry.name, slug)
        elif platform == "ashby":
            raw_posts = self.parse_ashby_json(data, entry.name, slug)
        elif platform == "workday":
            raw_posts = self.parse_workday_json(data, entry.name, slug)
        else:
            raw_posts = []

        filtered = [
            p
            for p in raw_posts
            if self._matches_hk_location(
                p.location,
                is_remote=bool(p.raw_payload.get("is_remote")),
            )
            and self._matches_role_relevance(
                p.title,
                str(p.raw_payload.get("department") or ""),
                self.profile,
            )
        ]
        return filtered, None

    @staticmethod
    def build_board_url(platform: str, slug: str) -> str:
        plat = platform.strip().lower()
        s = slug.strip()
        if not s:
            return ""
        if plat == "greenhouse":
            return f"https://boards-api.greenhouse.io/v1/boards/{s}/jobs?content=true"
        if plat == "lever":
            return f"https://api.lever.co/v0/postings/{s}?mode=json"
        if plat == "ashby":
            return f"https://api.ashbyhq.com/posting-api/job-board/{s}"
        if plat == "workday":
            parts = [p.strip() for p in s.split("/") if p.strip()]
            if len(parts) == 3:
                host, tenant, site = parts
                return f"https://{host}/wday/cxs/{tenant}/{site}/jobs"
        return ""

    @classmethod
    def parse_greenhouse_json(
        cls,
        data: Any,
        company_name: str,
        slug: str,
    ) -> list[RawJobPosting]:
        """Parse Greenhouse public jobs API JSON response."""
        jobs = data.get("jobs", []) if isinstance(data, dict) else []
        postings: list[RawJobPosting] = []
        for item in jobs:
            if not isinstance(item, dict):
                continue
            raw_id = str(item.get("id") or "").strip()
            title = str(item.get("title") or "").strip()
            url = str(item.get("absolute_url") or "").strip()
            if not raw_id or not title or not url:
                continue

            loc_obj = item.get("location") or {}
            loc_name = str(loc_obj.get("name") or "") if isinstance(loc_obj, dict) else ""
            raw_content = html.unescape(str(item.get("content") or ""))
            desc = html_to_clean_text(raw_content)

            depts = item.get("departments") or []
            dept_names = ", ".join(
                str(d.get("name") or "") for d in depts if isinstance(d, dict) and d.get("name")
            )
            posted_dt = parse_posted_datetime(str(item.get("updated_at") or item.get("first_published") or ""))

            postings.append(
                RawJobPosting(
                    source=cls.source_name,
                    source_job_id=f"greenhouse:{slug}:{raw_id}",
                    url=url,
                    title=title,
                    company=company_name,
                    location=loc_name or "Hong Kong",
                    description=desc,
                    posted_at=posted_dt,
                    posted_label=str(item.get("updated_at") or ""),
                    raw_payload={
                        "platform": "greenhouse",
                        "slug": slug,
                        "department": dept_names,
                        "is_remote": bool(_REMOTE_RE.search(loc_name)),
                    },
                )
            )
        return postings

    @classmethod
    def parse_lever_json(
        cls,
        data: Any,
        company_name: str,
        slug: str,
    ) -> list[RawJobPosting]:
        """Parse Lever public postings API JSON list."""
        items = data if isinstance(data, list) else []
        postings: list[RawJobPosting] = []
        for item in items:
            if not isinstance(item, dict):
                continue
            raw_id = str(item.get("id") or "").strip()
            title = str(item.get("text") or "").strip()
            url = str(item.get("hostedUrl") or "").strip()
            if not raw_id or not title or not url:
                continue

            cats = item.get("categories") or {}
            loc_name = str(cats.get("location") or "") if isinstance(cats, dict) else ""
            dept_name = str(cats.get("department") or cats.get("team") or "") if isinstance(cats, dict) else ""
            commitment = str(cats.get("commitment") or "") if isinstance(cats, dict) else ""
            workplace = str(item.get("workplaceType") or "")

            desc_parts: list[str] = []
            if item.get("descriptionPlain"):
                desc_parts.append(str(item["descriptionPlain"]).strip())
            elif item.get("description"):
                desc_parts.append(html_to_clean_text(str(item["description"])))
            for lst in item.get("lists") or []:
                if not isinstance(lst, dict):
                    continue
                heading = str(lst.get("text") or "").strip()
                body_html = str(lst.get("content") or "")
                body_clean = html_to_clean_text(body_html)
                if heading and body_clean:
                    desc_parts.append(f"{heading}\n{body_clean}")
                elif body_clean:
                    desc_parts.append(body_clean)
            if item.get("additionalPlain"):
                desc_parts.append(str(item["additionalPlain"]).strip())

            created_ms = item.get("createdAt")
            posted_dt: datetime | None = None
            if isinstance(created_ms, (int, float)) and created_ms > 0:
                posted_dt = datetime.fromtimestamp(created_ms / 1000.0, tz=UTC)

            work_mode = ""
            if workplace.lower() == "remote":
                work_mode = "Remote"
            elif workplace.lower() == "hybrid":
                work_mode = "Hybrid"
            elif workplace.lower() in ("onsite", "on-site"):
                work_mode = "Onsite"

            postings.append(
                RawJobPosting(
                    source=cls.source_name,
                    source_job_id=f"lever:{slug}:{raw_id}",
                    url=url,
                    title=title,
                    company=company_name,
                    location=loc_name or "Hong Kong",
                    description="\n\n".join(p for p in desc_parts if p),
                    employment_type=commitment,
                    work_mode=work_mode,
                    posted_at=posted_dt,
                    posted_label=posted_dt.date().isoformat() if posted_dt else "",
                    raw_payload={
                        "platform": "lever",
                        "slug": slug,
                        "department": dept_name,
                        "is_remote": workplace.lower() == "remote" or bool(_REMOTE_RE.search(loc_name)),
                    },
                )
            )
        return postings

    @classmethod
    def parse_ashby_json(
        cls,
        data: Any,
        company_name: str,
        slug: str,
    ) -> list[RawJobPosting]:
        """Parse Ashby public job-board API JSON response."""
        jobs = data.get("jobs", []) if isinstance(data, dict) else []
        postings: list[RawJobPosting] = []
        for item in jobs:
            if not isinstance(item, dict):
                continue
            raw_id = str(item.get("id") or "").strip()
            title = str(item.get("title") or "").strip()
            url = str(item.get("jobUrl") or item.get("applyUrl") or "").strip()
            if not raw_id or not title or not url:
                continue

            locs: list[str] = []
            if item.get("location"):
                locs.append(str(item["location"]).strip())
            for sec in item.get("secondaryLocations") or []:
                if isinstance(sec, dict) and sec.get("location"):
                    locs.append(str(sec["location"]).strip())
                elif isinstance(sec, str) and sec.strip():
                    locs.append(sec.strip())
            loc_joined = ", ".join(dict.fromkeys(locs))

            desc = str(item.get("descriptionPlain") or "").strip()
            if not desc and item.get("descriptionHtml"):
                desc = html_to_clean_text(str(item["descriptionHtml"]))

            posted_dt = parse_posted_datetime(str(item.get("publishedAt") or ""))
            is_remote = bool(item.get("isRemote")) or bool(_REMOTE_RE.search(loc_joined))
            dept_name = str(item.get("department") or item.get("team") or "")

            postings.append(
                RawJobPosting(
                    source=cls.source_name,
                    source_job_id=f"ashby:{slug}:{raw_id}",
                    url=url,
                    title=title,
                    company=company_name,
                    location=loc_joined or "Hong Kong",
                    description=desc,
                    employment_type=str(item.get("employmentType") or ""),
                    work_mode="Remote" if is_remote else "",
                    posted_at=posted_dt,
                    posted_label=str(item.get("publishedAt") or ""),
                    raw_payload={
                        "platform": "ashby",
                        "slug": slug,
                        "department": dept_name,
                        "is_remote": is_remote,
                    },
                )
            )
        return postings

    @classmethod
    def parse_workday_json(
        cls,
        data: Any,
        company_name: str,
        slug: str,
    ) -> list[RawJobPosting]:
        """Parse Workday CXS jobs POST JSON response (`slug` = `host/tenant/site`)."""
        parts = [p.strip() for p in slug.split("/") if p.strip()]
        host = parts[0] if len(parts) == 3 else ""
        site = parts[2] if len(parts) == 3 else ""

        jobs = data.get("jobPostings", []) if isinstance(data, dict) else []
        postings: list[RawJobPosting] = []
        for item in jobs:
            if not isinstance(item, dict):
                continue
            title = str(item.get("title") or "").strip()
            ext_path = str(item.get("externalPath") or "").strip()
            if not title or not ext_path:
                continue

            bullets = item.get("bulletFields") or []
            req_id = (
                str(bullets[0]).strip()
                if isinstance(bullets, list) and bullets and str(bullets[0]).strip()
                else ext_path.rstrip("/").split("/")[-1]
            )
            loc_name = str(item.get("locationsText") or "").strip() or "Hong Kong"
            posted_raw = str(item.get("postedOn") or "").strip()
            posted_clean = re.sub(r"^posted\s+", "", posted_raw, flags=re.IGNORECASE).replace("+", "")
            posted_dt = parse_posted_datetime(posted_clean)

            full_url = f"https://{host}/{site}{ext_path}" if (host and site) else ext_path
            postings.append(
                RawJobPosting(
                    source=cls.source_name,
                    source_job_id=f"workday:{slug}:{req_id}",
                    url=full_url,
                    title=title,
                    company=company_name,
                    location=loc_name,
                    description="",
                    employment_type=str(item.get("timeType") or ""),
                    posted_at=posted_dt,
                    posted_label=posted_raw,
                    raw_payload={
                        "platform": "workday",
                        "slug": slug,
                        "department": "",
                        "is_remote": bool(_REMOTE_RE.search(loc_name)),
                    },
                )
            )
        return postings

    @staticmethod
    def _matches_hk_location(location: str, *, is_remote: bool = False) -> bool:
        loc_text = (location or "").strip()
        if _HK_TOKENS_RE.search(loc_text):
            return True
        return bool((is_remote or _REMOTE_RE.search(loc_text)) and not _NON_HK_REGION_RE.search(loc_text))

    @staticmethod
    def _matches_role_relevance(title: str, department: str, profile: ProfileConfig) -> bool:
        title_lower = (title or "").lower()
        if any(_contains_word(title_lower, term) for term in _CORE_RELEVANCE_TERMS):
            return True
        for q in profile.search.queries:
            q_clean = q.query.strip().lower()
            if q_clean and _contains_word(title_lower, q_clean):
                return True
        return False
