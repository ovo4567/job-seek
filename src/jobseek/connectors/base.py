"""Base classes and shared HTTP helpers for job board connectors."""

from __future__ import annotations

import asyncio
import json
import random
import re
from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any

import httpx

from jobseek.config import ProfileConfig
from jobseek.models import RawJobPosting, SourceFetchReport

DEFAULT_HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
        "AppleWebKit/537.36 (KHTML, like Gecko) "
        "Chrome/131.0.0.0 Safari/537.36"
    ),
    "Accept-Language": "en-US,en;q=0.9,zh-HK;q=0.8",
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
}

_BLOCKED_MARKERS = (
    "cf-browser-verification",
    "just a moment...",
    "attention required! | cloudflare",
    "enable javascript and cookies to continue",
    "captcha",
    "authwall",
    "sign in to view",
)


@dataclass
class FetchOutcome:
    """Result returned by a connector sweep."""

    postings: list[RawJobPosting] = field(default_factory=list)
    report: SourceFetchReport = field(default_factory=lambda: SourceFetchReport(source="unknown"))
    clean_sweep: bool = False


def looks_like_anti_bot_or_gate(status_code: int, body_text: str) -> str | None:
    """Detect HTTP rate limits, bot walls, or auth gates without attempting bypass."""
    if status_code in (429, 999):
        return "rate_limited"
    if status_code in (401, 403):
        return "blocked"
    lower = (body_text or "")[:8000].lower()
    if any(marker in lower for marker in _BLOCKED_MARKERS):
        if "authwall" in lower or "sign in to view" in lower:
            return "auth_gated"
        return "blocked"
    return None


def extract_json_ld_jobs(html: str) -> list[dict[str, Any]]:
    """Extract schema.org JobPosting objects embedded via application/ld+json."""
    results: list[dict[str, Any]] = []
    pattern = re.compile(
        r'<script[^>]+type=["\']application/ld\+json["\'][^>]*>(.*?)</script>',
        re.IGNORECASE | re.DOTALL,
    )
    for match in pattern.finditer(html or ""):
        raw = match.group(1).strip()
        if not raw:
            continue
        try:
            parsed = json.loads(raw)
        except json.JSONDecodeError:
            continue
        items = parsed if isinstance(parsed, list) else [parsed]
        for item in items:
            if not isinstance(item, dict):
                continue
            if item.get("@type") == "JobPosting":
                results.append(item)
            elif "@graph" in item and isinstance(item["@graph"], list):
                for node in item["@graph"]:
                    if isinstance(node, dict) and node.get("@type") == "JobPosting":
                        results.append(node)
    return results


async def polite_delay(min_s: float = 0.8, max_s: float = 1.8) -> None:
    """Yield politely between outbound requests."""
    await asyncio.sleep(random.uniform(min_s, max_s))


class BaseConnector(ABC):
    """Abstract base class for live job board connectors."""

    source_name: str = "unknown"

    def __init__(
        self,
        profile: ProfileConfig,
        client: httpx.AsyncClient | None = None,
        known_enriched_ids: set[str] | None = None,
    ) -> None:
        self.profile = profile
        self._external_client = client
        self.known_enriched_ids: set[str] = known_enriched_ids or set()

    def _build_client(self) -> httpx.AsyncClient:
        return httpx.AsyncClient(
            headers=DEFAULT_HEADERS,
            timeout=httpx.Timeout(18.0),
            follow_redirects=True,
        )

    def should_enrich(self, post: RawJobPosting) -> bool:
        """Skip detail fetches for already-enriched, stale, or clearly senior/noise cards."""
        if post.source_job_id in self.known_enriched_ids:
            return False
        title_lower = post.title.lower()
        if self.profile.filters.hide_noise_roles and any(
            kw.strip().lower() in title_lower
            for kw in self.profile.filters.noise_title_keywords
            if kw.strip()
        ):
            return False
        if self.profile.filters.hide_senior_roles and any(
            re.search(rf"(?<![a-z0-9]){re.escape(kw.strip().lower())}(?![a-z0-9])", title_lower)
            for kw in self.profile.filters.senior_title_keywords
            if kw.strip()
        ):
            return False
        if post.posted_at is not None and self.profile.filters.hide_stale_posts:
            now = datetime.now(UTC)
            if (now.date() - post.posted_at.date()).days > self.profile.search.max_age_days:
                return False
        return True

    @abstractmethod
    async def fetch(self) -> FetchOutcome:
        """Fetch recent job postings across configured profile queries."""
