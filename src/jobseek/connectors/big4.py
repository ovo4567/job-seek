"""Official Big 4 Hong Kong career portal connector (Deloitte HK & EY HK)."""

from __future__ import annotations

import hashlib
import re
from typing import Any
from urllib.parse import parse_qs, urljoin, urlparse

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

DELOITTE_SITE_KEY = "SU649e304a6a9f0ef690533e9a"
DELOITTE_LIST_URL = f"https://ehjobs.deloitte.com.cn/wecruit/positionInfo/listPosition/{DELOITTE_SITE_KEY}"
DELOITTE_DETAIL_URL = (
    f"https://ehjobs.deloitte.com.cn/wecruit/positionInfo/listPositionDetail/{DELOITTE_SITE_KEY}"
)
DELOITTE_APPLY_URL_TMPL = (
    f"https://ehjobs.deloitte.com.cn/{DELOITTE_SITE_KEY}/pb/posDetail.html?postId={{post_id}}&postType=2"
)

EY_BASE = "https://careers.ey.com"
EY_SEARCH_URL = f"{EY_BASE}/ey/search/"
_EY_ID_RE = re.compile(r"/(\d{6,})(?:/|$)")

_BIG4_RELEVANCE_TERMS = (
    "data",
    "ai",
    "ml",
    "machine learning",
    "llm",
    "genai",
    "gen ai",
    "analytics",
    "analyst",
    "scientist",
    "consultant",
    "advisory",
    "risk",
    "digital",
    "transformation",
    "technology",
    "quant",
    "quantitative",
    "python",
    "cloud",
    "automation",
    "engineer",
    "engineering",
    "bi",
    "business intelligence",
    "decision",
    "strategy",
    "graduate",
    "trainee",
    "management trainee",
    "graduate trainee",
    "campus",
    "fresh graduate",
    "associate",
)


def _contains_term(text_lower: str, term: str) -> bool:
    t = term.strip().lower()
    if not t:
        return False
    escaped = re.escape(t)
    left = r"(?<![a-z0-9])" if t[0].isalnum() else ""
    right = r"(?![a-z0-9])" if t[-1].isalnum() else ""
    return bool(re.search(f"{left}{escaped}{right}", text_lower))


class Big4Connector(BaseConnector):
    """Direct fetcher for official Deloitte HK (Wecruit) and EY HK (SuccessFactors) portals."""

    source_name = "big4"

    def __init__(
        self,
        profile: ProfileConfig,
        client: httpx.AsyncClient | None = None,
        known_enriched_ids: set[str] | None = None,
    ) -> None:
        super().__init__(profile, client, known_enriched_ids=known_enriched_ids)

    async def fetch(self) -> FetchOutcome:
        report = SourceFetchReport(source=self.source_name)
        postings: list[RawJobPosting] = []
        seen_ids: set[str] = set()
        errors: list[str] = []
        clean_firms = 0

        owns_client = self._external_client is None
        client = self._external_client or self._build_client()
        try:
            deloitte_posts, del_err = await self._fetch_deloitte(client)
            if del_err:
                errors.append(del_err)
            else:
                clean_firms += 1
            for p in deloitte_posts:
                if p.source_job_id not in seen_ids:
                    seen_ids.add(p.source_job_id)
                    postings.append(p)

            await polite_delay(0.3, 0.6)

            ey_posts, ey_err = await self._fetch_ey(client)
            if ey_err:
                errors.append(ey_err)
            else:
                clean_firms += 1
            for p in ey_posts:
                if p.source_job_id not in seen_ids:
                    seen_ids.add(p.source_job_id)
                    postings.append(p)

            if postings and self.profile.search.fetch_details_limit > 0:
                enriched = 0
                for post in self.prioritize_for_enrichment(postings):
                    if enriched >= self.profile.search.fetch_details_limit:
                        break
                    if len(post.description) >= 300:
                        continue
                    await polite_delay(0.25, 0.5)
                    res = await self._enrich_with_client(client, post.url, post.source_job_id)
                    if res.get("status") == "ok":
                        if res.get("description"):
                            post.description = res["description"]
                        if res.get("posted_at") and post.posted_at is None:
                            post.posted_at = res["posted_at"]
                        enriched += 1
        finally:
            if owns_client:
                await client.aclose()

        if clean_firms == 0 and errors:
            report.status = "error"
            report.message = "; ".join(errors)
            return FetchOutcome(postings=[], report=report, clean_sweep=False)

        if errors:
            report.status = "partial"
            report.message = (
                f"Fetched {len(postings)} Big 4 HK roles ({'; '.join(errors)})."
            )
        elif not postings:
            report.status = "empty"
            report.message = "Connected to Deloitte HK & EY HK; 0 matching roles parsed."
        else:
            report.status = "ok"
            report.message = f"Fetched {len(postings)} matching Big 4 HK roles (Deloitte & EY)."

        return FetchOutcome(
            postings=postings,
            report=report,
            clean_sweep=(clean_firms == 2 and not errors),
        )

    async def _fetch_deloitte(self, client: httpx.AsyncClient) -> tuple[list[RawJobPosting], str | None]:
        collected: list[RawJobPosting] = []
        for page in range(1, 7):
            if page > 1:
                await polite_delay(0.25, 0.5)
            try:
                resp = await client.post(
                    DELOITTE_LIST_URL,
                    data={"recruitType": 2, "currentPage": page, "postName": "Hong Kong"},
                )
            except httpx.HTTPError as exc:
                return collected, f"Deloitte HK error ({exc.__class__.__name__})"

            gate = looks_like_anti_bot_or_gate(resp.status_code, resp.text)
            if gate:
                return collected, f"Deloitte HK {gate} ({resp.status_code})"
            if resp.status_code >= 400:
                return collected, f"Deloitte HK HTTP {resp.status_code}"

            try:
                payload = resp.json()
            except ValueError:
                return collected, "Deloitte HK returned invalid JSON"

            parsed = self.parse_deloitte_list_json(payload)
            for p in parsed:
                if self._is_relevant_title(p.title):
                    collected.append(p)

            page_form = ((payload.get("data") or {}).get("pageForm") or {}) if isinstance(payload, dict) else {}
            total_pages = int(page_form.get("totalPage") or 1)
            rows = page_form.get("pageData") or []
            if page >= total_pages or not rows:
                break

        return collected, None

    async def _fetch_ey(self, client: httpx.AsyncClient) -> tuple[list[RawJobPosting], str | None]:
        collected: list[RawJobPosting] = []
        for offset in (0, 25, 50):
            if offset > 0:
                await polite_delay(0.3, 0.6)
            try:
                resp = await client.get(
                    EY_SEARCH_URL,
                    params={
                        "q": "",
                        "locationsearch": "Hong Kong",
                        "sortColumn": "referencedate",
                        "sortDirection": "desc",
                        "startrow": offset,
                    },
                )
            except httpx.HTTPError as exc:
                return collected, f"EY HK error ({exc.__class__.__name__})"

            gate = looks_like_anti_bot_or_gate(resp.status_code, resp.text)
            if gate:
                return collected, f"EY HK {gate} ({resp.status_code})"
            if resp.status_code >= 400:
                return collected, f"EY HK HTTP {resp.status_code}"

            raw_count = resp.text.count('class="data-row"')
            parsed = self.parse_ey_search_html(resp.text)
            for p in parsed:
                if self._is_relevant_title(p.title):
                    collected.append(p)

            if raw_count < 25:
                break

        return collected, None

    def _is_relevant_title(self, title: str) -> bool:
        title_lower = (title or "").lower()
        if any(_contains_term(title_lower, term) for term in _BIG4_RELEVANCE_TERMS):
            return True
        for q in self.profile.search.queries:
            q_clean = q.query.strip().lower()
            if q_clean and _contains_term(title_lower, q_clean):
                return True
        return False

    async def enrich_single(self, url: str, source_job_id: str) -> dict[str, Any]:
        """Fetch full JD details for a single Deloitte HK or EY HK job posting."""
        owns_client = self._external_client is None
        client = self._external_client or self._build_client()
        try:
            return await self._enrich_with_client(client, url, source_job_id)
        finally:
            if owns_client:
                await client.aclose()

    async def _enrich_with_client(
        self, client: httpx.AsyncClient, url: str, source_job_id: str
    ) -> dict[str, Any]:
        sid = (source_job_id or "").strip()
        low_url = (url or "").lower()

        if sid.startswith("deloitte:") or "ehjobs.deloitte.com.cn" in low_url:
            post_id = sid.split(":", 1)[1] if sid.startswith("deloitte:") else ""
            if not post_id and url:
                qs = parse_qs(urlparse(url).query)
                post_id = (qs.get("postId") or [""])[0]
            if not post_id:
                return {"status": "error", "message": "Missing Deloitte postId."}
            try:
                resp = await client.post(
                    DELOITTE_DETAIL_URL,
                    data={"postId": post_id, "recruitType": 2},
                )
            except httpx.HTTPError as exc:
                return {"status": "error", "message": f"Deloitte request error ({exc.__class__.__name__})"}
            gate = looks_like_anti_bot_or_gate(resp.status_code, resp.text)
            if gate:
                return {"status": gate, "message": f"Deloitte returned {resp.status_code} ({gate})."}
            if resp.status_code >= 400:
                return {"status": "error", "message": f"Deloitte returned HTTP {resp.status_code}."}
            try:
                desc = self.parse_deloitte_detail_json(resp.json())
            except ValueError:
                return {"status": "error", "message": "Deloitte detail returned invalid JSON."}
            if not desc:
                return {"status": "empty", "message": "No full description found on Deloitte posting."}
            return {"status": "ok", "description": desc}

        if sid.startswith("ey:") or "careers.ey.com" in low_url:
            if not url:
                return {"status": "error", "message": "Missing EY job URL."}
            try:
                resp = await client.get(url)
            except httpx.HTTPError as exc:
                return {"status": "error", "message": f"EY request error ({exc.__class__.__name__})"}
            gate = looks_like_anti_bot_or_gate(resp.status_code, resp.text)
            if gate:
                return {"status": gate, "message": f"EY returned {resp.status_code} ({gate})."}
            if resp.status_code >= 400:
                return {"status": "error", "message": f"EY returned HTTP {resp.status_code}."}
            detail = self.parse_ey_detail_html(resp.text)
            if not detail.get("description"):
                return {"status": "empty", "message": "No full description found on EY page."}
            return {"status": "ok", **detail}

        return {
            "status": "unsupported",
            "message": "This Big 4 portal listing must be refreshed via browser bookmarklet.",
        }

    @classmethod
    def parse_deloitte_list_json(cls, data: Any) -> list[RawJobPosting]:
        """Parse Deloitte China/HK Wecruit listPosition JSON response."""
        page_form = ((data.get("data") or {}).get("pageForm") or {}) if isinstance(data, dict) else {}
        rows = page_form.get("pageData") or []
        postings: list[RawJobPosting] = []
        for item in rows:
            if not isinstance(item, dict):
                continue
            post_id = str(item.get("postId") or "").strip()
            title = str(item.get("postName") or "").strip()
            if not post_id or not title:
                continue
            work_place = str(item.get("workPlaceStr") or "").strip()
            comp_loc = str(item.get("company") or "").strip()
            is_hk = (
                "香港" in work_place
                or "hong kong" in work_place.lower()
                or "香港" in comp_loc
                or "hong kong" in title.lower()
            )
            if not is_hk:
                continue

            pub_raw = str(item.get("publishDate") or item.get("publishFirstDate") or "").strip()
            posted_dt = parse_posted_datetime(pub_raw)
            category = str(item.get("postTypeName") or "").strip()
            desc = f"Category: {category}" if category else ""

            postings.append(
                RawJobPosting(
                    source=cls.source_name,
                    source_job_id=f"deloitte:{post_id}",
                    url=DELOITTE_APPLY_URL_TMPL.format(post_id=post_id),
                    title=title,
                    company="Deloitte",
                    location="Hong Kong",
                    description=desc,
                    posted_at=posted_dt,
                    posted_label=pub_raw,
                    query_track_hint="Consultant",
                    raw_payload=item,
                )
            )
        return postings

    @classmethod
    def parse_deloitte_detail_json(cls, data: Any) -> str:
        """Extract clean full JD text from Deloitte Wecruit listPositionDetail JSON."""
        node = data.get("data") if isinstance(data, dict) else None
        if not isinstance(node, dict):
            return ""
        parts: list[str] = []
        for key in ("workContent", "serviceCondition"):
            raw = str(node.get(key) or "").strip()
            if raw:
                cleaned = html_to_clean_text(raw)
                if cleaned:
                    parts.append(cleaned)
        return "\n\n".join(parts)

    @classmethod
    def parse_ey_search_html(cls, html_text: str) -> list[RawJobPosting]:
        """Parse EY SuccessFactors search result table rows (`tr.data-row`)."""
        soup = BeautifulSoup(html_text or "", "lxml")
        postings: list[RawJobPosting] = []
        seen: set[str] = set()

        for row in soup.select("tr.data-row"):
            link = row.select_one("a.jobTitle-link")
            if not link:
                continue
            title = " ".join(link.get_text(" ", strip=True).split()).strip()
            href = str(link.get("href") or "").strip()
            if not title or not href:
                continue

            loc_el = row.select_one(".jobLocation")
            loc_text = " ".join(loc_el.get_text(" ", strip=True).split()).strip() if loc_el else ""
            is_hk = (
                "hong kong" in loc_text.lower()
                or "香港" in loc_text
                or (not loc_text and "hong-kong" in href.lower())
            )
            if not is_hk:
                continue

            id_match = _EY_ID_RE.search(href)
            job_id = id_match.group(1) if id_match else hashlib.sha1(href.encode("utf-8")).hexdigest()[:12]
            sid = f"ey:{job_id}"
            if sid in seen:
                continue
            seen.add(sid)

            date_el = row.select_one(".jobDate")
            date_label = " ".join(date_el.get_text(" ", strip=True).split()).strip() if date_el else ""
            posted_dt = parse_posted_datetime(date_label) if date_label else None

            postings.append(
                RawJobPosting(
                    source=cls.source_name,
                    source_job_id=sid,
                    url=urljoin(EY_BASE, href),
                    title=title,
                    company="EY",
                    location="Hong Kong",
                    description="",
                    posted_at=posted_dt,
                    posted_label=date_label,
                    query_track_hint="Consultant",
                )
            )
        return postings

    @classmethod
    def parse_ey_detail_html(cls, html_text: str) -> dict[str, Any]:
        """Extract full description and datePosted from an EY SuccessFactors job detail page."""
        soup = BeautifulSoup(html_text or "", "lxml")
        result: dict[str, Any] = {}
        desc_el = soup.select_one('.jobdescription, span.jobdescription, [itemprop="description"]')
        if desc_el:
            desc = html_to_clean_text(str(desc_el))
            if desc:
                result["description"] = desc

        date_meta = soup.select_one('meta[itemprop="datePosted"]')
        date_el = soup.select_one('[itemprop="datePosted"]')
        raw_date = ""
        if date_meta and date_meta.get("content"):
            raw_date = str(date_meta["content"]).strip()
        elif date_el:
            raw_date = date_el.get_text(" ", strip=True)
        if raw_date:
            parsed = parse_posted_datetime(raw_date)
            if parsed is not None:
                result["posted_at"] = parsed
        return result
