"""CTgoodjobs Hong Kong public search and job listing parser."""

from __future__ import annotations

import hashlib
import json
import re
from typing import Any
from urllib.parse import urljoin

import httpx
from bs4 import BeautifulSoup

from jobseek.config import ProfileConfig
from jobseek.connectors.base import (
    BaseConnector,
    FetchOutcome,
    extract_json_ld_jobs,
    looks_like_anti_bot_or_gate,
    polite_delay,
)
from jobseek.models import RawJobPosting, SourceFetchReport
from jobseek.normalize import html_to_clean_text, parse_posted_datetime

CTGOODJOBS_BASE = "https://jobs.ctgoodjobs.hk"
_CT_ID_RE = re.compile(r"/job/(\d{5,})(?:/|$)|/job/[^/]*?(\d{5,})(?:[/?#.]|$)|[?&]job_id=(\d+)")

_CT_CATEGORY_TARGETS: list[tuple[tuple[str, ...], str, str]] = [
    (
        ("ai", "ml", "llm", "genai", "machine learning", "mlops"),
        f"{CTGOODJOBS_BASE}/jobs/jobs-in-information-technology/machine-learning-ai",
        "AI / ML",
    ),
    (
        ("data", "analytics", "scientist"),
        f"{CTGOODJOBS_BASE}/jobs/jobs-in-information-technology/data-analytics-data-science-big-data",
        "Data",
    ),
    (
        ("business analyst", "analyst"),
        f"{CTGOODJOBS_BASE}/jobs/jobs-in-information-technology/business-analyst",
        "Analyst",
    ),
    (
        ("consultant", "transformation"),
        f"{CTGOODJOBS_BASE}/jobs/jobs-in-information-technology/technical-consulting",
        "Consultant",
    ),
    (
        ("consultant", "advisory", "strategy"),
        f"{CTGOODJOBS_BASE}/jobs/jobs-in-professional-services/business-consultancy",
        "Consultant",
    ),
    (
        ("quant", "risk", "fintech", "analyst"),
        f"{CTGOODJOBS_BASE}/jobs/jobs-in-banking-finance/quantitative-analytics",
        "Analyst",
    ),
    (
        ("management trainee", "trainee"),
        f"{CTGOODJOBS_BASE}/jobs/management-trainee-jobs",
        "Graduate / MT",
    ),
    (
        ("graduate trainee", "graduate", "fresh graduate"),
        f"{CTGOODJOBS_BASE}/jobs/graduate-trainee-jobs",
        "Graduate / MT",
    ),
]


class CTgoodjobsConnector(BaseConnector):
    """Connector for jobs.ctgoodjobs.hk public job listings."""

    source_name = "ctgoodjobs"

    def __init__(
        self,
        profile: ProfileConfig,
        client: httpx.AsyncClient | None = None,
        known_enriched_ids: set[str] | None = None,
    ) -> None:
        super().__init__(profile, client, known_enriched_ids=known_enriched_ids)

    async def fetch(self) -> FetchOutcome:
        report = SourceFetchReport(source=self.source_name)
        seen_ids: set[str] = set()
        postings: list[RawJobPosting] = []
        blocked_reason: str | None = None
        any_success = False
        last_http_error = ""

        targets = self.build_category_targets()

        owns_client = self._external_client is None
        client = self._external_client or self._build_client()
        try:
            for idx, (url, track_hint) in enumerate(targets):
                if idx > 0:
                    await polite_delay(0.5, 1.0)
                try:
                    resp = await client.get(url)
                except httpx.HTTPError as exc:
                    last_http_error = f"Network error fetching CTgoodjobs ({exc.__class__.__name__})"
                    continue

                gate = looks_like_anti_bot_or_gate(resp.status_code, resp.text)
                if gate:
                    blocked_reason = gate
                    report.status = gate
                    report.message = (
                        f"CTgoodjobs returned {resp.status_code} ({gate}). "
                        "Use CTgoodjobs alert emails or browser capture instead."
                    )
                    break

                if resp.status_code >= 400:
                    last_http_error = f"CTgoodjobs returned HTTP {resp.status_code}"
                    continue

                any_success = True
                parsed = self.parse_search_html(resp.text, query_track_hint=track_hint)
                for item in parsed[: self.profile.search.max_results_per_query]:
                    if item.source_job_id in seen_ids:
                        continue
                    seen_ids.add(item.source_job_id)
                    postings.append(item)

            if any_success and not blocked_reason and self.profile.search.fetch_details_limit > 0:
                enriched = 0
                for post in self.prioritize_for_enrichment(postings):
                    if enriched >= self.profile.search.fetch_details_limit:
                        break
                    if len(post.description) >= 350:
                        continue
                    await polite_delay(0.35, 0.7)
                    try:
                        detail_resp = await client.get(post.url)
                        if detail_resp.status_code == 200 and not looks_like_anti_bot_or_gate(
                            detail_resp.status_code, detail_resp.text
                        ):
                            detail = self.parse_detail_html(detail_resp.text)
                            if detail.get("description"):
                                post.description = detail["description"]
                            if detail.get("salary_text") and not post.salary_text:
                                post.salary_text = detail["salary_text"]
                            if detail.get("posted_at") and post.posted_at is None:
                                post.posted_at = detail["posted_at"]
                            enriched += 1
                    except httpx.HTTPError:
                        break
        finally:
            if owns_client:
                await client.aclose()

        if blocked_reason and not postings:
            return FetchOutcome(postings=[], report=report, clean_sweep=False)

        if not any_success and report.status == "ok":
            report.status = "error"
            report.message = last_http_error or "Unable to reach CTgoodjobs search pages."
        elif any_success and not postings:
            report.status = "empty"
            report.message = "Connected to CTgoodjobs, 0 matching job cards parsed."
        else:
            report.status = "partial" if blocked_reason else "ok"
            report.message = f"Fetched {len(postings)} unique CTgoodjobs listings."

        return FetchOutcome(
            postings=postings,
            report=report,
            clean_sweep=(any_success and blocked_reason is None),
        )

    async def enrich_single(self, url: str, source_job_id: str) -> dict[str, Any]:
        """Fetch full JD details for a single CTgoodjobs posting."""
        if not url:
            return {"status": "error", "message": "Missing CTgoodjobs URL."}
        owns_client = self._external_client is None
        client = self._external_client or self._build_client()
        try:
            try:
                resp = await client.get(url)
            except httpx.HTTPError as exc:
                return {"status": "error", "message": f"CTgoodjobs request error ({exc.__class__.__name__})"}
            gate = looks_like_anti_bot_or_gate(resp.status_code, resp.text)
            if gate:
                return {"status": gate, "message": f"CTgoodjobs returned {resp.status_code} ({gate})."}
            if resp.status_code >= 400:
                return {"status": "error", "message": f"CTgoodjobs returned HTTP {resp.status_code}."}
            detail = self.parse_detail_html(resp.text)
            if not detail.get("description") and not detail.get("salary_text"):
                return {"status": "empty", "message": "No full description found on CTgoodjobs page."}
            return {"status": "ok", **detail}
        finally:
            if owns_client:
                await client.aclose()

    def build_category_targets(self) -> list[tuple[str, str]]:
        """Map configured search queries to CTgoodjobs' verified category URLs."""
        max_age = self.profile.search.max_age_days
        post_date_param = ""
        if max_age <= 1:
            post_date_param = "?post_date=1"
        elif max_age <= 3:
            post_date_param = "?post_date=2"
        elif max_age <= 7:
            post_date_param = "?post_date=3"

        chosen: list[tuple[str, str]] = []
        seen_urls: set[str] = set()
        query_blob = " ".join(q.query.lower() for q in self.profile.search.queries)

        for keywords, base_url, track in _CT_CATEGORY_TARGETS:
            if not query_blob or any(kw in query_blob for kw in keywords):
                full_url = f"{base_url}{post_date_param}"
                if full_url not in seen_urls:
                    seen_urls.add(full_url)
                    chosen.append((full_url, track))

        if not chosen:
            chosen.append(
                (
                    f"{CTGOODJOBS_BASE}/jobs/jobs-in-information-technology/data-analytics-data-science-big-data{post_date_param}",
                    "Data",
                )
            )
        return chosen

    @staticmethod
    def build_search_url(query: str) -> str:
        lower = query.strip().lower()
        for keywords, base_url, _ in _CT_CATEGORY_TARGETS:
            if any(kw in lower for kw in keywords):
                return f"{base_url}?post_date=3"
        return f"{CTGOODJOBS_BASE}/jobs?post_date=3"

    @classmethod
    def parse_search_html(
        cls,
        html: str,
        *,
        query_track_hint: str = "",
    ) -> list[RawJobPosting]:
        """Parse CTgoodjobs listings from Next.js __next_f payload, JSON-LD, or DOM cards."""
        postings = cls._parse_next_f_preview_jobs(html, query_track_hint=query_track_hint)
        if postings:
            return postings

        postings = cls._parse_json_ld(html, query_track_hint=query_track_hint)
        if postings:
            return postings

        postings = cls._parse_json_ld_itemlist(html, query_track_hint=query_track_hint)
        if postings:
            return postings

        return cls._parse_dom_cards(html, query_track_hint=query_track_hint)

    @classmethod
    def parse_detail_html(cls, html: str) -> dict[str, Any]:
        result: dict[str, Any] = {}
        for ld in extract_json_ld_jobs(html):
            desc = html_to_clean_text(str(ld.get("description") or ""))
            if desc:
                result["description"] = desc
            if ld.get("datePosted"):
                result["posted_at"] = parse_posted_datetime(str(ld["datePosted"]))
            base_salary = ld.get("baseSalary")
            if isinstance(base_salary, dict):
                val = base_salary.get("value")
                if isinstance(val, dict):
                    raw_val = val.get("value")
                    lo, hi = val.get("minValue"), val.get("maxValue")
                    curr = base_salary.get("currency", "HKD")
                    if lo and hi:
                        result["salary_text"] = f"{curr} {lo}-{hi}"
                    elif raw_val and str(raw_val).upper() != "N/A":
                        result["salary_text"] = f"{curr} {raw_val}"
            break
        if not result.get("description"):
            soup = BeautifulSoup(html or "", "lxml")
            detail_el = soup.select_one(
                ".job-detail, .job-description, #job-description, [data-testid='job-description'], main"
            )
            if detail_el:
                result["description"] = html_to_clean_text(str(detail_el))
        return result

    @classmethod
    def _parse_next_f_preview_jobs(cls, html: str, *, query_track_hint: str) -> list[RawJobPosting]:
        postings: list[RawJobPosting] = []
        seen: set[str] = set()
        decoder = json.JSONDecoder()
        text = html or ""
        cursor = 0

        while True:
            idx = text.find("self.__next_f.push(", cursor)
            if idx == -1:
                break
            comma = text.find(",", idx)
            if comma == -1:
                break
            pos = comma + 1
            while pos < len(text) and text[pos].isspace():
                pos += 1
            cursor = pos + 1
            if pos >= len(text) or text[pos] != '"':
                continue
            try:
                decoded, next_pos = decoder.raw_decode(text, pos)
                cursor = max(cursor, next_pos)
            except json.JSONDecodeError:
                continue
            if not isinstance(decoded, str) or "previewJobs" not in decoded:
                continue

            pj_key = decoded.find('"previewJobs"')
            colon = decoded.find(":", pj_key)
            if colon == -1:
                continue
            start = colon + 1
            while start < len(decoded) and decoded[start].isspace():
                start += 1
            try:
                preview_obj, _ = decoder.raw_decode(decoded, start)
            except json.JSONDecodeError:
                continue
            jobs = preview_obj.get("jobs") if isinstance(preview_obj, dict) else None
            if not isinstance(jobs, list):
                continue

            for item in jobs:
                if not isinstance(item, dict):
                    continue
                job_id = str(item.get("jobId") or "").strip()
                title = str(item.get("jobTitle") or "").strip()
                url = str(item.get("url") or "").strip()
                if not job_id or not title or job_id in seen:
                    continue
                seen.add(job_id)

                company = str(item.get("companyName") or "Confidential").strip()
                locs = item.get("locations") or []
                location = ", ".join(str(x) for x in locs if x) if isinstance(locs, list) and locs else "Hong Kong"

                pub = item.get("publishTime") or {}
                posted_ts = str(pub.get("timestamp") or pub.get("date") or "")
                posted_display = str(pub.get("display") or posted_ts)

                salary_str = ""
                sal_obj = item.get("salary") or {}
                if isinstance(sal_obj, dict):
                    val = str(sal_obj.get("salaryValue") or "").strip()
                    if val and val.upper() != "N/A":
                        salary_str = val
                    elif sal_obj.get("salaryFrom") and sal_obj.get("salaryTo"):
                        salary_str = f"HKD {sal_obj['salaryFrom']}-{sal_obj['salaryTo']}"

                emp_type = ""
                emp_list = item.get("empTypes") or []
                if isinstance(emp_list, list) and emp_list and isinstance(emp_list[0], dict):
                    emp_type = str(emp_list[0].get("name") or "")

                desc_parts: list[str] = []
                exp = item.get("experience") or {}
                if isinstance(exp, dict) and exp.get("from") is not None:
                    lo = exp.get("from")
                    hi = exp.get("to")
                    if hi and hi != 20 and hi >= lo:
                        desc_parts.append(f"{lo}-{hi} years experience")
                    else:
                        desc_parts.append(f"{lo}+ years experience")
                highlights = item.get("highlights") or []
                if isinstance(highlights, list) and highlights:
                    desc_parts.append("\n".join(f"- {h}" for h in highlights if h))
                areas = item.get("jobareas") or []
                if isinstance(areas, list) and areas:
                    desc_parts.append("Categories: " + ", ".join(str(a) for a in areas if a))

                postings.append(
                    RawJobPosting(
                        source="ctgoodjobs",
                        source_job_id=job_id,
                        url=urljoin(CTGOODJOBS_BASE, url),
                        title=title,
                        company=company,
                        location=location,
                        description="\n".join(desc_parts),
                        salary_text=salary_str,
                        employment_type=emp_type,
                        posted_at=parse_posted_datetime(posted_ts or posted_display),
                        posted_label=posted_display,
                        query_track_hint=query_track_hint,
                        raw_payload=item,
                    )
                )
        return postings

    @classmethod
    def _parse_json_ld(cls, html: str, *, query_track_hint: str) -> list[RawJobPosting]:
        postings: list[RawJobPosting] = []
        for ld in extract_json_ld_jobs(html):
            url = str(ld.get("url") or "")
            title = str(ld.get("title") or "").strip()
            if not url or not title:
                continue
            job_id = cls._extract_job_id(url, title)
            org = ld.get("hiringOrganization") or {}
            company = str(org.get("name") if isinstance(org, dict) else org or "Confidential").strip()
            postings.append(
                RawJobPosting(
                    source="ctgoodjobs",
                    source_job_id=job_id,
                    url=urljoin(CTGOODJOBS_BASE, url),
                    title=title,
                    company=company,
                    location="Hong Kong",
                    description=html_to_clean_text(str(ld.get("description") or "")),
                    posted_at=parse_posted_datetime(str(ld.get("datePosted") or "")),
                    posted_label=str(ld.get("datePosted") or ""),
                    query_track_hint=query_track_hint,
                    raw_payload=ld,
                )
            )
        return postings

    @classmethod
    def _parse_json_ld_itemlist(cls, html: str, *, query_track_hint: str) -> list[RawJobPosting]:
        postings: list[RawJobPosting] = []
        pattern = re.compile(
            r'<script[^>]+type=["\']application/ld\+json["\'][^>]*>(.*?)</script>',
            re.IGNORECASE | re.DOTALL,
        )
        for match in pattern.finditer(html or ""):
            try:
                data = json.loads(match.group(1).strip())
            except json.JSONDecodeError:
                continue
            if not isinstance(data, dict) or data.get("@type") != "ItemList":
                continue
            for item in data.get("itemListElement", []):
                if not isinstance(item, dict):
                    continue
                url = str(item.get("url") or "").strip()
                title = str(item.get("name") or "").strip()
                if not url or not title:
                    continue
                job_id = cls._extract_job_id(url, title)
                postings.append(
                    RawJobPosting(
                        source="ctgoodjobs",
                        source_job_id=job_id,
                        url=urljoin(CTGOODJOBS_BASE, url),
                        title=title,
                        company="See Listing",
                        location="Hong Kong",
                        query_track_hint=query_track_hint,
                    )
                )
        return postings

    @classmethod
    def _parse_dom_cards(cls, html: str, *, query_track_hint: str) -> list[RawJobPosting]:
        soup = BeautifulSoup(html or "", "lxml")
        cards = soup.select(
            "article.job-card, .job-item, .job-list-item, [data-job-id], li.list-group-item"
        )
        postings: list[RawJobPosting] = []
        for card in cards:
            link = card.select_one('a[href*="/job/"], a.job-title, h2 a, h3 a')
            if not link:
                continue
            href = str(link.get("href") or "")
            if not href:
                continue
            full_url = urljoin(CTGOODJOBS_BASE, href.split("?")[0])
            title = link.get_text(" ", strip=True)
            if not title:
                continue
            job_id = str(card.get("data-job-id") or cls._extract_job_id(full_url, title))

            comp_el = card.select_one(".company-name, .job-company, [data-testid='company-name']")
            loc_el = card.select_one(".job-location, .location")
            sal_el = card.select_one(".job-salary, .salary")
            date_el = card.select_one(".post-date, .job-date, time")
            desc_el = card.select_one(".job-summary, .job-desc, p")

            posted_label = date_el.get_text(" ", strip=True) if date_el else ""
            dt_attr = str(date_el.get("datetime") or "") if date_el else ""

            postings.append(
                RawJobPosting(
                    source="ctgoodjobs",
                    source_job_id=job_id,
                    url=full_url,
                    title=title,
                    company=comp_el.get_text(" ", strip=True) if comp_el else "Confidential",
                    location=loc_el.get_text(" ", strip=True) if loc_el else "Hong Kong",
                    description=desc_el.get_text(" ", strip=True) if desc_el else "",
                    salary_text=sal_el.get_text(" ", strip=True) if sal_el else "",
                    posted_at=parse_posted_datetime(dt_attr or posted_label),
                    posted_label=posted_label,
                    query_track_hint=query_track_hint,
                )
            )
        return postings

    @staticmethod
    def _extract_job_id(url: str, title: str) -> str:
        match = _CT_ID_RE.search(url)
        if match:
            return match.group(1) or match.group(2) or match.group(3)
        return hashlib.sha1(f"{url}::{title}".encode()).hexdigest()[:12]
