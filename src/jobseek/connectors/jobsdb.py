"""JobsDB Hong Kong public search and job posting parser."""

from __future__ import annotations

import json
import re
from typing import Any
from urllib.parse import quote_plus, urljoin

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

JOBSDB_BASE = "https://hk.jobsdb.com"
_JOB_ID_RE = re.compile(r"/job/(\d+)")


class JobsDBConnector(BaseConnector):
    """Connector for hk.jobsdb.com public job listings."""

    source_name = "jobsdb"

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

        owns_client = self._external_client is None
        client = self._external_client or self._build_client()
        try:
            for idx, q_cfg in enumerate(self.profile.search.queries):
                if idx > 0:
                    await polite_delay(0.5, 1.0)
                url = self.build_search_url(q_cfg.query)
                try:
                    resp = await client.get(url)
                except httpx.HTTPError as exc:
                    last_http_error = f"Network error fetching JobsDB ({exc.__class__.__name__})"
                    continue

                gate = looks_like_anti_bot_or_gate(resp.status_code, resp.text)
                if gate:
                    blocked_reason = gate
                    report.status = gate
                    report.message = (
                        f"JobsDB returned {resp.status_code} ({gate}). "
                        "Use JobsDB email alerts or the browser bookmarklet to ingest without blocks."
                    )
                    break

                if resp.status_code >= 400:
                    last_http_error = f"JobsDB returned HTTP {resp.status_code}"
                    continue

                any_success = True
                parsed = self.parse_search_html(resp.text, query_track_hint=q_cfg.track)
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
                    if len(post.description) >= 450:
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
            report.message = last_http_error or "Unable to reach JobsDB search results."
        elif any_success and not postings:
            report.status = "empty"
            report.message = "Connected to JobsDB, 0 matching cards parsed."
        elif blocked_reason and postings:
            report.status = "partial"
        else:
            report.status = "ok"
            report.message = f"Fetched {len(postings)} unique JobsDB listings."

        return FetchOutcome(
            postings=postings,
            report=report,
            clean_sweep=(any_success and blocked_reason is None),
        )

    async def enrich_single(self, url: str, source_job_id: str) -> dict[str, Any]:
        """Fetch full JD details for a single JobsDB posting."""
        target_url = url or f"{JOBSDB_BASE}/job/{source_job_id}"
        owns_client = self._external_client is None
        client = self._external_client or self._build_client()
        try:
            try:
                resp = await client.get(target_url)
            except httpx.HTTPError as exc:
                return {"status": "error", "message": f"JobsDB request error ({exc.__class__.__name__})"}
            gate = looks_like_anti_bot_or_gate(resp.status_code, resp.text)
            if gate:
                return {"status": gate, "message": f"JobsDB returned {resp.status_code} ({gate})."}
            if resp.status_code >= 400:
                return {"status": "error", "message": f"JobsDB returned HTTP {resp.status_code}."}
            detail = self.parse_detail_html(resp.text)
            if not detail.get("description") and not detail.get("salary_text"):
                return {"status": "empty", "message": "No full description found on JobsDB page."}
            return {"status": "ok", **detail}
        finally:
            if owns_client:
                await client.aclose()

    @staticmethod
    def build_search_url(query: str) -> str:
        slug = re.sub(r"[^a-z0-9]+", "-", query.strip().lower()).strip("-")
        if slug:
            return f"{JOBSDB_BASE}/{slug}-jobs?sortmode=ListedDate"
        return f"{JOBSDB_BASE}/jobs?keywords={quote_plus(query)}&sortmode=ListedDate"

    @classmethod
    def parse_search_html(
        cls,
        html: str,
        *,
        query_track_hint: str = "",
    ) -> list[RawJobPosting]:
        """Parse JobsDB search HTML from embedded SEEK state, JSON-LD, or DOM cards."""
        postings = cls._parse_seek_redux_data(html, query_track_hint=query_track_hint)
        if postings:
            return postings

        postings = cls._parse_json_ld(html, query_track_hint=query_track_hint)
        if postings:
            return postings

        return cls._parse_dom_cards(html, query_track_hint=query_track_hint)

    @classmethod
    def parse_detail_html(cls, html: str) -> dict[str, Any]:
        """Extract full description, salary, and datePosted from a JobsDB job detail page."""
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
                    lo, hi = val.get("minValue"), val.get("maxValue")
                    curr = base_salary.get("currency", "HKD")
                    if lo and hi:
                        result["salary_text"] = f"{curr} {lo}-{hi}"
            break

        if not result.get("description"):
            soup = BeautifulSoup(html, "lxml")
            desc_el = soup.select_one(
                '[data-automation="jobAdDetails"], [data-testid="job-details"], main'
            )
            if desc_el:
                result["description"] = html_to_clean_text(str(desc_el))
        return result

    @classmethod
    def _parse_seek_redux_data(cls, html: str, *, query_track_hint: str) -> list[RawJobPosting]:
        marker = "window.SEEK_REDUX_DATA"
        idx = (html or "").find(marker)
        if idx == -1:
            return []
        eq_pos = html.find("=", idx)
        if eq_pos == -1:
            return []
        start = eq_pos + 1
        while start < len(html) and html[start].isspace():
            start += 1
        try:
            payload, _ = json.JSONDecoder().raw_decode(html, start)
        except json.JSONDecodeError:
            return []
        if not isinstance(payload, dict):
            return []

        results_node = (
            payload.get("results", {}).get("results", {}).get("jobs")
            or payload.get("results", {}).get("jobs")
            or []
        )
        postings: list[RawJobPosting] = []
        for job in results_node:
            if not isinstance(job, dict):
                continue
            job_id = str(job.get("id") or "").strip()
            title = str(job.get("title") or "").strip()
            if not job_id or not title:
                continue
            adv = job.get("advertiser") or {}
            company = str(
                job.get("companyName")
                or (adv.get("description") if isinstance(adv, dict) else None)
                or "Confidential"
            ).strip()
            loc = ""
            locations = job.get("locations")
            if isinstance(locations, list) and locations and isinstance(locations[0], dict):
                loc = str(locations[0].get("label") or "")
            if not loc:
                loc = str(job.get("location") or "Hong Kong")

            bullets = job.get("bulletPoints") or []
            teaser = str(job.get("teaser") or "")
            desc_parts = [teaser] if teaser else []
            if isinstance(bullets, list) and bullets:
                desc_parts.append("\n".join(f"- {b}" for b in bullets if b))

            work_types = job.get("workTypes")
            emp_type = str(job.get("workType") or "")
            if not emp_type and isinstance(work_types, list) and work_types:
                emp_type = ", ".join(str(wt) for wt in work_types if wt)

            work_mode = ""
            arr = (job.get("workArrangements") or {}).get("data")
            if isinstance(arr, list) and arr and isinstance(arr[0], dict):
                lbl = (arr[0].get("label") or {}).get("text")
                if lbl:
                    lbl_lower = str(lbl).lower()
                    if "hybrid" in lbl_lower:
                        work_mode = "Hybrid"
                    elif "remote" in lbl_lower:
                        work_mode = "Remote"
                    elif "on-site" in lbl_lower or "onsite" in lbl_lower:
                        work_mode = "Onsite"

            listing_date = str(job.get("listingDate") or "")
            listing_label = str(job.get("listingDateDisplay") or listing_date)

            postings.append(
                RawJobPosting(
                    source="jobsdb",
                    source_job_id=job_id,
                    url=f"{JOBSDB_BASE}/job/{job_id}",
                    title=title,
                    company=company,
                    location=loc,
                    description="\n\n".join(desc_parts).strip(),
                    salary_text=str(job.get("salaryLabel") or ""),
                    employment_type=emp_type,
                    work_mode=work_mode,
                    posted_at=parse_posted_datetime(listing_date),
                    posted_label=listing_label,
                    query_track_hint=query_track_hint,
                    raw_payload=job,
                )
            )
        return postings

    @classmethod
    def _parse_json_ld(cls, html: str, *, query_track_hint: str) -> list[RawJobPosting]:
        postings: list[RawJobPosting] = []
        for ld in extract_json_ld_jobs(html):
            url = str(ld.get("url") or "")
            id_match = _JOB_ID_RE.search(url)
            job_id = id_match.group(1) if id_match else str(ld.get("identifier", {}).get("value") or "")
            title = str(ld.get("title") or "").strip()
            if not job_id or not title:
                continue
            org = ld.get("hiringOrganization") or {}
            company = str(org.get("name") if isinstance(org, dict) else org or "Confidential").strip()
            loc_obj = ld.get("jobLocation") or {}
            loc = "Hong Kong"
            if isinstance(loc_obj, dict):
                addr = loc_obj.get("address") or {}
                if isinstance(addr, dict):
                    loc = str(addr.get("addressLocality") or addr.get("addressRegion") or "Hong Kong")
            postings.append(
                RawJobPosting(
                    source="jobsdb",
                    source_job_id=job_id,
                    url=url or f"{JOBSDB_BASE}/job/{job_id}",
                    title=title,
                    company=company,
                    location=loc,
                    description=html_to_clean_text(str(ld.get("description") or "")),
                    posted_at=parse_posted_datetime(str(ld.get("datePosted") or "")),
                    posted_label=str(ld.get("datePosted") or ""),
                    query_track_hint=query_track_hint,
                    raw_payload=ld,
                )
            )
        return postings

    @classmethod
    def _parse_dom_cards(cls, html: str, *, query_track_hint: str) -> list[RawJobPosting]:
        soup = BeautifulSoup(html or "", "lxml")
        cards = soup.select(
            'article[data-job-id], [data-automation="normalJob"], [data-testid="job-card"]'
        )
        postings: list[RawJobPosting] = []
        for card in cards:
            link = card.select_one('a[data-automation="jobTitle"], a[href*="/job/"]')
            if not link:
                continue
            href = str(link.get("href") or "")
            full_url = urljoin(JOBSDB_BASE, href.split("?")[0])
            id_match = _JOB_ID_RE.search(full_url)
            job_id = str(card.get("data-job-id") or (id_match.group(1) if id_match else "")).strip()
            title = link.get_text(" ", strip=True)
            if not job_id or not title:
                continue

            comp_el = card.select_one('[data-automation="jobCompany"], [data-testid="company-name"]')
            loc_el = card.select_one('[data-automation="jobLocation"], [data-testid="job-location"]')
            sal_el = card.select_one('[data-automation="jobSalary"], [data-testid="job-salary"]')
            date_el = card.select_one('[data-automation="jobListingDate"], time')
            desc_el = card.select_one('[data-automation="jobShortDescription"], [data-testid="job-snippet"]')

            posted_label = date_el.get_text(" ", strip=True) if date_el else ""
            datetime_attr = str(date_el.get("datetime") or "") if date_el else ""

            postings.append(
                RawJobPosting(
                    source="jobsdb",
                    source_job_id=job_id,
                    url=full_url,
                    title=title,
                    company=comp_el.get_text(" ", strip=True) if comp_el else "Confidential",
                    location=loc_el.get_text(" ", strip=True) if loc_el else "Hong Kong",
                    description=desc_el.get_text(" ", strip=True) if desc_el else "",
                    salary_text=sal_el.get_text(" ", strip=True) if sal_el else "",
                    posted_at=parse_posted_datetime(datetime_attr or posted_label),
                    posted_label=posted_label,
                    query_track_hint=query_track_hint,
                )
            )
        return postings
