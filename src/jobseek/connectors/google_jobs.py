"""Google Search Jobs aggregator connector (SerpAPI / SearchAPI.io + browser URL helpers)."""

from __future__ import annotations

import hashlib
import re
from typing import Any
from urllib.parse import quote, quote_plus

import httpx

from jobseek.config import AppSettings, ProfileConfig
from jobseek.connectors.base import (
    BaseConnector,
    FetchOutcome,
    extract_json_ld_jobs,
    looks_like_anti_bot_or_gate,
    polite_delay,
)
from jobseek.models import RawJobPosting, SourceFetchReport
from jobseek.normalize import html_to_clean_text, parse_posted_datetime

SERPAPI_ENDPOINT = "https://serpapi.com/search.json"
SEARCHAPI_ENDPOINT = "https://www.searchapi.io/api/v1/search"
GOOGLE_JOBS_SEARCH_BASE = "https://www.google.com/search"

_AGGREGATOR_HOST_HINTS = (
    "linkedin.com",
    "jobsdb.com",
    "ctgoodjobs.hk",
    "indeed.com",
    "glassdoor.com",
    "recruit.com.hk",
    "monster.com",
    "ziprecruiter.com",
    "jooble.org",
    "adzuna.",
    "simplyhired.",
)
_POSTED_EXT_RE = re.compile(r"\b(?:ago|today|yesterday|just\s+posted)\b", re.IGNORECASE)
_EMP_EXT_RE = re.compile(
    r"\b(?:full[- ]?time|part[- ]?time|contract(?:or)?|internship|temporary|permanent)\b",
    re.IGNORECASE,
)
_SALARY_EXT_RE = re.compile(
    r"(?:hk\$|hkd|\$|usd|a\s+(?:month|year|hour)|per\s+(?:month|year|hour))",
    re.IGNORECASE,
)


class GoogleJobsConnector(BaseConnector):
    """Connector for Google Search's job aggregator via official SERP API providers."""

    source_name = "google_jobs"

    def __init__(
        self,
        profile: ProfileConfig,
        client: httpx.AsyncClient | None = None,
        known_enriched_ids: set[str] | None = None,
        settings: AppSettings | None = None,
    ) -> None:
        super().__init__(profile, client, known_enriched_ids=known_enriched_ids)
        self.settings = settings

    def _resolve_provider(self) -> tuple[str, str, str] | None:
        """Return (provider_name, endpoint_url, api_key) if configured."""
        if self.settings is None:
            return None
        preferred = self.settings.google_jobs_provider.strip().lower()
        serp_key = self.settings.serpapi_api_key.strip()
        searchapi_key = self.settings.searchapi_api_key.strip()

        if preferred == "searchapi" and searchapi_key:
            return ("searchapi", SEARCHAPI_ENDPOINT, searchapi_key)
        if preferred == "serpapi" and serp_key:
            return ("serpapi", SERPAPI_ENDPOINT, serp_key)
        if serp_key:
            return ("serpapi", SERPAPI_ENDPOINT, serp_key)
        if searchapi_key:
            return ("searchapi", SEARCHAPI_ENDPOINT, searchapi_key)
        return None

    def _select_queries(self) -> list[tuple[str, str]]:
        """Group configured profile queries by track (<=4 calls) to stay within free API quotas."""
        queries = [q for q in self.profile.search.queries if q.query.strip()]
        if not queries:
            return [("data analyst OR data scientist OR ai engineer", "Data")]
        if len(queries) <= 4:
            return [(q.query.strip(), q.track) for q in queries]

        grouped: dict[str, list[str]] = {}
        for q_cfg in queries:
            track = q_cfg.track.strip() or "Data"
            grouped.setdefault(track, [])
            term = q_cfg.query.strip()
            if term not in grouped[track]:
                grouped[track].append(term)

        selected: list[tuple[str, str]] = []
        for track, terms in grouped.items():
            if len(terms) == 1:
                expr = terms[0]
            else:
                expr = " OR ".join(f'"{t}"' for t in terms[:3])
            selected.append((expr, track))
        return selected[:4]

    async def fetch(self) -> FetchOutcome:
        report = SourceFetchReport(source=self.source_name)
        provider_info = self._resolve_provider()
        if provider_info is None:
            report.status = "unconfigured"
            report.message = (
                "No Google Jobs API key configured in .env "
                "(set JOBSEEK_SERPAPI_API_KEY or JOBSEEK_SEARCHAPI_API_KEY), "
                "or use Import -> Google Jobs Bookmarklet / Alert Emails."
            )
            return FetchOutcome(postings=[], report=report, clean_sweep=False)

        provider_name, endpoint, api_key = provider_info
        gl = (self.settings.google_jobs_gl if self.settings else "hk") or "hk"
        hl = (self.settings.google_jobs_hl if self.settings else "en") or "en"
        location = self.profile.search.location.strip() or "Hong Kong"

        queries = self._select_queries()
        seen_ids: set[str] = set()
        postings: list[RawJobPosting] = []
        blocked_reason: str | None = None
        any_success = False
        last_error = ""

        owns_client = self._external_client is None
        client = self._external_client or self._build_client()
        try:
            for idx, (query_expr, track_hint) in enumerate(queries):
                if idx > 0:
                    await polite_delay(0.4, 0.8)

                params: dict[str, str] = {
                    "engine": "google_jobs",
                    "q": f"{query_expr} {location}" if location.lower() not in query_expr.lower() else query_expr,
                    "location": location,
                    "gl": gl,
                    "hl": hl,
                    "api_key": api_key,
                }

                try:
                    resp = await client.get(endpoint, params=params)
                except httpx.HTTPError as exc:
                    last_error = f"Network error fetching Google Jobs via {provider_name} ({exc.__class__.__name__})"
                    continue

                if resp.status_code == 429:
                    blocked_reason = "rate_limited"
                    report.status = "rate_limited"
                    report.message = (
                        f"Google Jobs API ({provider_name}) returned HTTP 429 (quota or rate limit reached)."
                    )
                    break

                if resp.status_code in (401, 403):
                    blocked_reason = "auth_gated"
                    report.status = "auth_gated"
                    report.message = (
                        f"Google Jobs API ({provider_name}) rejected the API key (HTTP {resp.status_code})."
                    )
                    break

                gate = looks_like_anti_bot_or_gate(resp.status_code, resp.text)
                if gate:
                    blocked_reason = gate
                    report.status = gate
                    report.message = f"Google Jobs API ({provider_name}) returned {resp.status_code} ({gate})."
                    break

                if resp.status_code >= 400:
                    last_error = f"Google Jobs API ({provider_name}) returned HTTP {resp.status_code}"
                    continue

                try:
                    payload = resp.json()
                except ValueError:
                    last_error = f"Invalid JSON response from Google Jobs API ({provider_name})."
                    continue

                if isinstance(payload, dict) and payload.get("error"):
                    err_text = str(payload["error"]).strip()
                    lower_err = err_text.lower()
                    if "hasn't returned any results" in lower_err or "no results" in lower_err:
                        any_success = True
                        continue
                    if "invalid api key" in lower_err or "unauthorized" in lower_err:
                        blocked_reason = "auth_gated"
                        report.status = "auth_gated"
                        report.message = f"Google Jobs API ({provider_name}): {err_text}"
                        break
                    if "limit" in lower_err or "quota" in lower_err or "credits" in lower_err:
                        blocked_reason = "rate_limited"
                        report.status = "rate_limited"
                        report.message = f"Google Jobs API ({provider_name}): {err_text}"
                        break
                    last_error = f"Google Jobs API ({provider_name}): {err_text}"
                    continue

                any_success = True
                parsed = self.parse_api_response(
                    payload,
                    query_track_hint=track_hint,
                    location_fallback=location,
                    hl=hl,
                    gl=gl,
                )
                for item in parsed[: self.profile.search.max_results_per_query]:
                    if item.source_job_id in seen_ids:
                        continue
                    seen_ids.add(item.source_job_id)
                    postings.append(item)
        finally:
            if owns_client:
                await client.aclose()

        if blocked_reason and not postings:
            return FetchOutcome(postings=[], report=report, clean_sweep=False)

        if not any_success and report.status == "ok":
            report.status = "error"
            report.message = last_error or f"Unable to reach Google Jobs via {provider_name}."
        elif any_success and not postings:
            report.status = "empty"
            report.message = f"Connected to Google Jobs ({provider_name}), 0 matching postings returned."
        elif blocked_reason and postings:
            report.status = "partial"
            report.message = f"Fetched {len(postings)} Google Jobs listings via {provider_name} (stopped early: {blocked_reason})."
        else:
            report.status = "ok"
            report.message = f"Fetched {len(postings)} unique Google Jobs listings via {provider_name}."

        return FetchOutcome(
            postings=postings,
            report=report,
            clean_sweep=(any_success and blocked_reason is None),
        )

    @staticmethod
    def build_browser_search_url(
        query: str,
        *,
        location: str = "Hong Kong",
        hl: str = "en",
        gl: str = "hk",
        htidocid: str = "",
    ) -> str:
        """Build a Google Search Jobs URL (`ibp=htl;jobs`) suitable for opening in a browser."""
        q_clean = query.strip()
        loc_clean = location.strip()
        if loc_clean and loc_clean.lower() not in q_clean.lower():
            full_q = f"{q_clean} jobs {loc_clean}".strip()
        else:
            full_q = f"{q_clean} jobs".strip() if "job" not in q_clean.lower() else q_clean

        base = (
            f"{GOOGLE_JOBS_SEARCH_BASE}"
            f"?q={quote_plus(full_q)}"
            f"&ibp=htl;jobs"
            f"&hl={quote_plus(hl)}"
            f"&gl={quote_plus(gl)}"
        )
        if htidocid.strip():
            return f"{base}#fpstate=tldetail&htivrt=jobs&htidocid={quote(htidocid.strip(), safe='')}"
        return base

    @classmethod
    def build_quick_launch_links(
        cls,
        profile: ProfileConfig,
        *,
        hl: str = "en",
        gl: str = "hk",
    ) -> list[dict[str, str]]:
        """Generate 1-click Google Jobs HK search links from the user's configured queries."""
        location = profile.search.location.strip() or "Hong Kong"
        links: list[dict[str, str]] = []
        seen: set[str] = set()
        for q_cfg in profile.search.queries:
            q_text = q_cfg.query.strip()
            if not q_text or q_text.lower() in seen:
                continue
            seen.add(q_text.lower())
            links.append(
                {
                    "query": q_text,
                    "track": q_cfg.track,
                    "url": cls.build_browser_search_url(
                        q_text,
                        location=location,
                        hl=hl,
                        gl=gl,
                    ),
                }
            )
        return links

    @classmethod
    def parse_api_response(
        cls,
        payload: dict[str, Any],
        *,
        query_track_hint: str = "",
        location_fallback: str = "Hong Kong",
        hl: str = "en",
        gl: str = "hk",
    ) -> list[RawJobPosting]:
        """Parse SerpAPI / SearchAPI.io `google_jobs` JSON payloads into RawJobPosting records."""
        if not isinstance(payload, dict):
            return []
        jobs_list = payload.get("jobs_results") or []
        if not isinstance(jobs_list, list):
            return []

        postings: list[RawJobPosting] = []
        seen_ids: set[str] = set()

        for item in jobs_list:
            if not isinstance(item, dict):
                continue
            title = str(item.get("title") or "").strip()
            if not title:
                continue
            company = str(item.get("company_name") or "Confidential").strip() or "Confidential"
            location = str(item.get("location") or location_fallback).strip() or location_fallback
            raw_job_id = str(item.get("job_id") or "").strip()

            url = cls._pick_best_url(
                item,
                title=title,
                company=company,
                location=location,
                hl=hl,
                gl=gl,
                raw_job_id=raw_job_id,
            )
            source_job_id = cls._normalize_job_id(raw_job_id, title, company, url)
            if source_job_id in seen_ids:
                continue
            seen_ids.add(source_job_id)

            description = cls._extract_description(item)
            posted_label, salary_text, emp_type, work_mode = cls._extract_extensions(item)

            postings.append(
                RawJobPosting(
                    source=cls.source_name,
                    source_job_id=source_job_id,
                    url=url,
                    title=title,
                    company=company,
                    location=location,
                    description=description,
                    salary_text=salary_text,
                    employment_type=emp_type,
                    work_mode=work_mode,
                    posted_at=parse_posted_datetime(posted_label),
                    posted_label=posted_label,
                    query_track_hint=query_track_hint,
                    raw_payload={
                        "via": item.get("via", ""),
                        "job_id": raw_job_id,
                        "share_link": item.get("share_link", ""),
                        "apply_options": item.get("apply_options", []),
                        "detected_extensions": item.get("detected_extensions", {}),
                        "extensions": item.get("extensions", []),
                    },
                )
            )
        return postings

    @classmethod
    def parse_search_html(
        cls,
        html: str,
        *,
        query_track_hint: str = "",
    ) -> list[RawJobPosting]:
        """Extract schema.org JobPosting JSON-LD records from saved Google Jobs HTML."""
        postings: list[RawJobPosting] = []
        seen_ids: set[str] = set()
        for ld in extract_json_ld_jobs(html):
            title = str(ld.get("title") or "").strip()
            if not title:
                continue
            org = ld.get("hiringOrganization") or {}
            company = str(org.get("name") if isinstance(org, dict) else org or "Confidential").strip()
            url = str(ld.get("url") or "").strip() or cls.build_browser_search_url(f"{title} {company}")
            ident = ld.get("identifier")
            raw_id = str(ident.get("value") if isinstance(ident, dict) else ident or "").strip()
            job_id = cls._normalize_job_id(raw_id, title, company, url)
            if job_id in seen_ids:
                continue
            seen_ids.add(job_id)

            loc_obj = ld.get("jobLocation") or {}
            location = "Hong Kong"
            if isinstance(loc_obj, dict):
                addr = loc_obj.get("address") or {}
                if isinstance(addr, dict):
                    location = str(
                        addr.get("addressLocality") or addr.get("addressRegion") or "Hong Kong"
                    )

            postings.append(
                RawJobPosting(
                    source=cls.source_name,
                    source_job_id=job_id,
                    url=url,
                    title=title,
                    company=company,
                    location=location,
                    description=html_to_clean_text(str(ld.get("description") or "")),
                    posted_at=parse_posted_datetime(str(ld.get("datePosted") or "")),
                    posted_label=str(ld.get("datePosted") or ""),
                    query_track_hint=query_track_hint,
                    raw_payload=ld,
                )
            )
        return postings

    @classmethod
    def _pick_best_url(
        cls,
        item: dict[str, Any],
        *,
        title: str,
        company: str,
        location: str,
        hl: str,
        gl: str,
        raw_job_id: str,
    ) -> str:
        apply_options = item.get("apply_options") or []
        valid_links: list[str] = []
        if isinstance(apply_options, list):
            for opt in apply_options:
                if isinstance(opt, dict):
                    link = str(opt.get("link") or "").strip()
                    if link.startswith("http"):
                        valid_links.append(link)

        # Prefer a direct employer career portal link over generic aggregators when available
        for link in valid_links:
            lower_link = link.lower()
            if not any(host in lower_link for host in _AGGREGATOR_HOST_HINTS):
                return link
        if valid_links:
            return valid_links[0]

        share_link = str(item.get("share_link") or "").strip()
        if share_link.startswith("http"):
            return share_link

        return cls.build_browser_search_url(
            f"{title} {company}",
            location=location,
            hl=hl,
            gl=gl,
            htidocid=raw_job_id,
        )

    @staticmethod
    def _extract_description(item: dict[str, Any]) -> str:
        desc = html_to_clean_text(str(item.get("description") or ""))
        if desc:
            return desc

        highlights = item.get("job_highlights") or []
        if not isinstance(highlights, list):
            return ""
        sections: list[str] = []
        for sec in highlights:
            if not isinstance(sec, dict):
                continue
            sec_title = str(sec.get("title") or "").strip()
            sec_items = sec.get("items") or []
            if not isinstance(sec_items, list) or not sec_items:
                continue
            bullets = "\n".join(f"- {str(x).strip()}" for x in sec_items if str(x).strip())
            if bullets:
                sections.append(f"{sec_title}:\n{bullets}" if sec_title else bullets)
        return "\n\n".join(sections).strip()

    @staticmethod
    def _extract_extensions(item: dict[str, Any]) -> tuple[str, str, str, str]:
        detected = item.get("detected_extensions") or {}
        if not isinstance(detected, dict):
            detected = {}
        raw_exts = item.get("extensions") or []
        ext_list = [str(e).strip() for e in raw_exts if str(e).strip()] if isinstance(raw_exts, list) else []

        posted_label = str(detected.get("posted_at") or "").strip()
        salary_text = str(detected.get("salary") or "").strip()
        emp_type = str(detected.get("schedule_type") or "").strip()
        work_mode = "Remote" if detected.get("work_from_home") else ""

        for ext in ext_list:
            lower = ext.lower()
            if not posted_label and _POSTED_EXT_RE.search(ext):
                posted_label = ext
            elif not emp_type and _EMP_EXT_RE.search(ext):
                emp_type = ext
            elif not salary_text and _SALARY_EXT_RE.search(ext):
                salary_text = ext
            if not work_mode:
                if "work from home" in lower or "remote" in lower:
                    work_mode = "Remote"
                elif "hybrid" in lower:
                    work_mode = "Hybrid"

        return posted_label, salary_text, emp_type, work_mode

    @staticmethod
    def _normalize_job_id(raw_job_id: str, title: str, company: str, url: str) -> str:
        clean = raw_job_id.strip()
        if clean:
            if len(clean) <= 80 and not any(ch.isspace() for ch in clean):
                return clean
            return "gj_" + hashlib.sha1(clean.encode("utf-8")).hexdigest()[:20]
        seed = f"{company.lower()}::{title.lower()}::{url}"
        return "gj_" + hashlib.sha1(seed.encode("utf-8")).hexdigest()[:20]
