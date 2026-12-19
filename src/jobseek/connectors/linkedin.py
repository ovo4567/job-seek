"""LinkedIn Hong Kong public guest job search connector."""

from __future__ import annotations

import re
from typing import Any
from urllib.parse import quote_plus

import httpx
from bs4 import BeautifulSoup

from jobseek.config import ProfileConfig
from jobseek.connectors.base import (
    BaseConnector,
    FetchOutcome,
    looks_like_anti_bot_or_gate,
    polite_delay,
)
from jobseek.models import RawJobPosting, SourceFetchReport
from jobseek.normalize import html_to_clean_text, parse_posted_datetime

LINKEDIN_GUEST_SEARCH = "https://www.linkedin.com/jobs-guest/jobs/api/seeMoreJobPostings/search"
LINKEDIN_GUEST_DETAIL = "https://www.linkedin.com/jobs-guest/jobs/api/jobPosting"
_LI_ID_RE = re.compile(r"(?:jobPosting:|/jobs/view/(?:[^/]*-)?)(\d{6,})")


class LinkedInConnector(BaseConnector):
    """Polite connector using LinkedIn's public guest job search HTML fragments."""

    source_name = "linkedin"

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

        batched_queries = self._batch_queries()

        owns_client = self._external_client is None
        client = self._external_client or self._build_client()
        try:
            for idx, (query_expr, track_hint) in enumerate(batched_queries):
                if idx > 0:
                    await polite_delay(1.8, 3.0)
                url = self.build_search_url(
                    query_expr,
                    location=self.profile.search.location,
                    max_age_days=self.profile.search.max_age_days,
                )
                try:
                    resp = await client.get(url)
                except httpx.HTTPError as exc:
                    last_http_error = f"Network error fetching LinkedIn ({exc.__class__.__name__})"
                    continue

                gate = looks_like_anti_bot_or_gate(resp.status_code, resp.text)
                if gate:
                    blocked_reason = gate
                    report.status = gate
                    report.message = (
                        f"LinkedIn returned {resp.status_code} ({gate}). "
                        "Use LinkedIn email alerts or the 1-click bookmarklet to import jobs reliably."
                    )
                    break

                if resp.status_code >= 400:
                    last_http_error = f"LinkedIn returned HTTP {resp.status_code}"
                    continue

                any_success = True
                parsed = self.parse_search_html(resp.text, query_track_hint=track_hint)
                for item in parsed[: self.profile.search.max_results_per_query]:
                    if item.source_job_id in seen_ids:
                        continue
                    seen_ids.add(item.source_job_id)
                    postings.append(item)

            detail_cap = min(self.profile.search.fetch_details_limit, 10)
            if any_success and not blocked_reason and detail_cap > 0:
                enriched = 0
                for post in self.prioritize_for_enrichment(postings):
                    if enriched >= detail_cap:
                        break
                    if len(post.description) >= 300:
                        continue
                    await polite_delay(1.4, 2.4)
                    try:
                        detail_resp = await client.get(f"{LINKEDIN_GUEST_DETAIL}/{post.source_job_id}")
                        if looks_like_anti_bot_or_gate(detail_resp.status_code, detail_resp.text):
                            break
                        if detail_resp.status_code == 200:
                            desc = self.parse_detail_html(detail_resp.text)
                            if desc:
                                post.description = desc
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
            report.message = last_http_error or "Unable to reach LinkedIn guest search endpoint."
        elif any_success and not postings:
            report.status = "empty"
            report.message = "Connected to LinkedIn guest search, 0 matching postings returned."
        else:
            report.status = "partial" if blocked_reason else "ok"
            report.message = f"Fetched {len(postings)} unique LinkedIn listings."

        return FetchOutcome(
            postings=postings,
            report=report,
            clean_sweep=(any_success and blocked_reason is None),
        )

    async def enrich_single(self, url: str, source_job_id: str) -> dict[str, Any]:
        """Fetch full JD details for a single LinkedIn guest posting."""
        target_url = f"{LINKEDIN_GUEST_DETAIL}/{source_job_id}" if source_job_id else url
        if not target_url:
            return {"status": "error", "message": "Missing LinkedIn job ID or URL."}
        owns_client = self._external_client is None
        client = self._external_client or self._build_client()
        try:
            try:
                resp = await client.get(target_url)
            except httpx.HTTPError as exc:
                return {"status": "error", "message": f"LinkedIn request error ({exc.__class__.__name__})"}
            gate = looks_like_anti_bot_or_gate(resp.status_code, resp.text)
            if gate:
                return {"status": gate, "message": f"LinkedIn returned {resp.status_code} ({gate})."}
            if resp.status_code >= 400:
                return {"status": "error", "message": f"LinkedIn returned HTTP {resp.status_code}."}
            desc = self.parse_detail_html(resp.text)
            if not desc:
                return {"status": "empty", "message": "No full description found on LinkedIn guest page."}
            return {"status": "ok", "description": desc}
        finally:
            if owns_client:
                await client.aclose()

    def _batch_queries(self) -> list[tuple[str, str]]:
        """Group queries into <=2 boolean OR searches to stay well below LinkedIn rate limits."""
        queries = self.profile.search.queries
        if not queries:
            return [('("data analyst" OR "data scientist" OR "ai engineer" OR "analytics consultant")', "Data")]
        if len(queries) <= 2:
            return [(q.query, q.track) for q in queries]

        mid = (len(queries) + 1) // 2
        batches: list[tuple[str, str]] = []
        for group in (queries[:mid], queries[mid:]):
            expr = " OR ".join(f'"{q.query.strip()}"' for q in group if q.query.strip())
            if expr:
                batches.append((f"({expr})", group[0].track))
        return batches[:2]

    @staticmethod
    def build_search_url(
        query: str,
        *,
        location: str = "Hong Kong",
        max_age_days: int = 7,
    ) -> str:
        seconds = max(1, max_age_days) * 86400
        return (
            f"{LINKEDIN_GUEST_SEARCH}"
            f"?keywords={quote_plus(query.strip())}"
            f"&location={quote_plus(location.strip())}"
            f"&f_TPR=r{seconds}"
            f"&sortBy=DD"
        )

    @classmethod
    def parse_search_html(
        cls,
        html: str,
        *,
        query_track_hint: str = "",
    ) -> list[RawJobPosting]:
        """Parse LinkedIn guest search <li> card fragments."""
        soup = BeautifulSoup(html or "", "lxml")
        cards = soup.select("li, div.base-card")
        postings: list[RawJobPosting] = []
        seen: set[str] = set()

        for card in cards:
            link = card.select_one("a.base-card__full-link, a[href*='/jobs/view/']")
            if not link:
                continue
            href = str(link.get("href") or "").split("?")[0]
            urn_node = card.select_one("[data-entity-urn]")
            urn = str(
                card.get("data-entity-urn")
                or (urn_node.get("data-entity-urn") if urn_node else "")
                or ""
            )

            id_match = _LI_ID_RE.search(urn) or _LI_ID_RE.search(href)
            if not id_match:
                continue
            job_id = id_match.group(1)
            if job_id in seen:
                continue
            seen.add(job_id)

            title_el = card.select_one("h3.base-search-card__title, h3, .base-search-card__title")
            title = (title_el.get_text(" ", strip=True) if title_el else link.get_text(" ", strip=True)).strip()
            if not title:
                continue

            comp_el = card.select_one("h4.base-search-card__subtitle, h4, .hidden-nested-link")
            loc_el = card.select_one(".job-search-card__location")
            time_el = card.select_one("time")

            posted_label = time_el.get_text(" ", strip=True) if time_el else ""
            dt_attr = str(time_el.get("datetime") or "") if time_el else ""

            postings.append(
                RawJobPosting(
                    source="linkedin",
                    source_job_id=job_id,
                    url=href or f"https://www.linkedin.com/jobs/view/{job_id}/",
                    title=title,
                    company=comp_el.get_text(" ", strip=True) if comp_el else "Unknown Company",
                    location=loc_el.get_text(" ", strip=True) if loc_el else "Hong Kong",
                    description="",
                    posted_at=parse_posted_datetime(dt_attr or posted_label),
                    posted_label=posted_label,
                    query_track_hint=query_track_hint,
                )
            )
        return postings

    @classmethod
    def parse_detail_html(cls, html: str) -> str:
        soup = BeautifulSoup(html or "", "lxml")
        desc_el = soup.select_one(
            ".show-more-less-html__markup, .description__text, section.description"
        )
        if not desc_el:
            return ""
        return html_to_clean_text(str(desc_el))
