"""Email alert parser (.eml / HTML / plain text) and optional IMAP sync."""

from __future__ import annotations

import email
import hashlib
import imaplib
import re
from contextlib import suppress
from datetime import datetime
from email.message import Message
from email.utils import parsedate_to_datetime
from typing import Any
from urllib.parse import parse_qs, unquote, urlparse

from bs4 import BeautifulSoup

from jobseek.models import RawJobPosting

_JOBSDB_URL_RE = re.compile(r"https?://[^\s\"'<>]*jobsdb\.com[^\s\"'<>]*", re.IGNORECASE)
_LINKEDIN_URL_RE = re.compile(r"https?://[^\s\"'<>]*linkedin\.com[^\s\"'<>]*", re.IGNORECASE)
_CTGOODJOBS_URL_RE = re.compile(r"https?://[^\s\"'<>]*ctgoodjobs\.hk[^\s\"'<>]*", re.IGNORECASE)
_GOOGLE_JOBS_URL_RE = re.compile(
    r"https?://[^\s\"'<>]*google\.[a-z.]+/[^\s\"'<>]*(?:htl;jobs|htidocid|htivrt=jobs|/url\?)[^\s\"'<>]*",
    re.IGNORECASE,
)

_JOBSDB_ID_RE = re.compile(r"/job/(\d+)")
_LINKEDIN_ID_RE = re.compile(r"/jobs/view/(?:[^/]*-)?(\d{6,})|[?&]currentJobId=(\d{6,})")
_CT_ID_RE = re.compile(r"/job/[^/]*?(\d{5,})|[?&]job_id=(\d+)")
_GOOGLE_JOBS_ID_RE = re.compile(r"htidocid=([^&#\s]+)", re.IGNORECASE)


def parse_eml_bytes(raw_bytes: bytes) -> list[RawJobPosting]:
    """Parse an RFC822 .eml file into RawJobPosting records."""
    msg = email.message_from_bytes(raw_bytes)
    return parse_email_message(msg)


def parse_email_message(msg: Message) -> list[RawJobPosting]:
    """Extract job postings from a parsed email.message.Message."""
    sender = str(msg.get("From") or "").lower()
    subject = str(msg.get("Subject") or "")
    date_header = str(msg.get("Date") or "")
    email_dt: datetime | None = None
    if date_header:
        try:
            email_dt = parsedate_to_datetime(date_header)
        except (TypeError, ValueError):
            email_dt = None

    html_body, text_body = _extract_email_bodies(msg)
    source_hint = _detect_source_hint(sender, subject, html_body or text_body)
    if html_body:
        postings = parse_alert_html(html_body, source_hint=source_hint, fallback_date=email_dt)
        if postings:
            return postings
    if text_body:
        return parse_alert_text(text_body, source_hint=source_hint, fallback_date=email_dt)
    return []


def parse_alert_html(
    html: str,
    *,
    source_hint: str = "",
    fallback_date: datetime | None = None,
) -> list[RawJobPosting]:
    """Parse HTML job alert digests from LinkedIn, JobsDB, or CTgoodjobs."""
    soup = BeautifulSoup(html or "", "lxml")
    postings: list[RawJobPosting] = []
    seen_keys: set[tuple[str, str]] = set()

    for anchor in soup.find_all("a", href=True):
        href = _unwrap_redirect_url(str(anchor["href"]).strip())
        detected = _classify_job_url(href)
        if not detected:
            continue
        source, job_id, clean_url = detected
        if (source, job_id) in seen_keys:
            continue

        title = " ".join(anchor.get_text(" ", strip=True).split()).strip()
        if not title or len(title) < 3 or _is_boilerplate_link_text(title):
            continue

        company, location, snippet = _extract_context_near_anchor(anchor, title)
        seen_keys.add((source, job_id))
        postings.append(
            RawJobPosting(
                source=source or source_hint or "email",
                source_job_id=job_id,
                url=clean_url,
                title=title,
                company=company or "See Listing",
                location=location or "Hong Kong",
                description=snippet,
                posted_at=fallback_date,
                posted_label="Email Alert",
            )
        )
    return postings


def parse_alert_text(
    text: str,
    *,
    source_hint: str = "",
    fallback_date: datetime | None = None,
) -> list[RawJobPosting]:
    """Fallback parser for plain-text or pasted email alerts containing job URLs."""
    lines = [ln.strip() for ln in (text or "").splitlines() if ln.strip()]
    postings: list[RawJobPosting] = []
    seen_keys: set[tuple[str, str]] = set()

    for idx, line in enumerate(lines):
        urls = (
            _JOBSDB_URL_RE.findall(line)
            + _LINKEDIN_URL_RE.findall(line)
            + _CTGOODJOBS_URL_RE.findall(line)
            + _GOOGLE_JOBS_URL_RE.findall(line)
        )
        for raw_url in urls:
            unwrapped = _unwrap_redirect_url(raw_url)
            detected = _classify_job_url(unwrapped)
            if not detected:
                continue
            source, job_id, clean_url = detected
            if (source, job_id) in seen_keys:
                continue
            seen_keys.add((source, job_id))
            prev_line = lines[idx - 1] if idx > 0 else ""
            prev2_line = lines[idx - 2] if idx > 1 else ""
            title = prev_line if prev_line and "http" not in prev_line else f"Job {job_id}"
            company = prev2_line if prev2_line and "http" not in prev2_line else "See Listing"
            postings.append(
                RawJobPosting(
                    source=source or source_hint or "email",
                    source_job_id=job_id,
                    url=clean_url,
                    title=title,
                    company=company,
                    location="Hong Kong",
                    description=line,
                    posted_at=fallback_date,
                    posted_label="Email Alert",
                )
            )
    return postings


def fetch_imap_alert_emails(
    *,
    host: str,
    port: int,
    username: str,
    password: str,
    folder: str = "INBOX",
    max_messages: int = 25,
) -> list[RawJobPosting]:
    """Connect to user's IMAP mailbox and extract JobsDB/LinkedIn/CTgoodjobs alert emails."""
    if not (host and username and password):
        raise ValueError("IMAP host, username, and password must be configured.")

    postings: list[RawJobPosting] = []
    seen: set[tuple[str, str]] = set()
    client = imaplib.IMAP4_SSL(host, port)
    try:
        client.login(username, password)
        client.select(folder, readonly=True)
        status, data = client.search(None, "ALL")
        if status != "OK" or not data or not data[0]:
            return []

        msg_ids = data[0].split()[-max_messages:]
        for msg_id in reversed(msg_ids):
            res_status, msg_data = client.fetch(msg_id, "(RFC822)")
            if res_status != "OK" or not msg_data:
                continue
            for part in msg_data:
                if isinstance(part, tuple) and len(part) >= 2:
                    msg = email.message_from_bytes(part[1])
                    sender = str(msg.get("From") or "").lower()
                    subject = str(msg.get("Subject") or "").lower()
                    if not any(
                        kw in sender or kw in subject
                        for kw in (
                            "jobsdb",
                            "linkedin",
                            "ctgoodjobs",
                            "job alert",
                            "new jobs for",
                            "jobs-noreply@google.com",
                        )
                    ):
                        continue
                    for post in parse_email_message(msg):
                        key = (post.source, post.source_job_id)
                        if key not in seen:
                            seen.add(key)
                            postings.append(post)
    finally:
        with suppress(imaplib.IMAP4.error, OSError):
            client.logout()

    return postings


def _extract_email_bodies(msg: Message) -> tuple[str, str]:
    html_parts: list[str] = []
    text_parts: list[str] = []
    if msg.is_multipart():
        for part in msg.walk():
            ctype = part.get_content_type()
            disp = str(part.get("Content-Disposition") or "").lower()
            if "attachment" in disp:
                continue
            payload = part.get_payload(decode=True)
            if payload is None:
                continue
            charset = part.get_content_charset() or "utf-8"
            decoded = payload.decode(charset, errors="replace")
            if ctype == "text/html":
                html_parts.append(decoded)
            elif ctype == "text/plain":
                text_parts.append(decoded)
    else:
        payload = msg.get_payload(decode=True)
        if payload is not None:
            charset = msg.get_content_charset() or "utf-8"
            decoded = payload.decode(charset, errors="replace")
            if msg.get_content_type() == "text/html":
                html_parts.append(decoded)
            else:
                text_parts.append(decoded)
    return "\n".join(html_parts), "\n".join(text_parts)


def _detect_source_hint(sender: str, subject: str, body: str) -> str:
    combined = f"{sender} {subject} {body[:1000]}".lower()
    if "jobsdb" in combined:
        return "jobsdb"
    if "linkedin" in combined:
        return "linkedin"
    if "ctgoodjobs" in combined:
        return "ctgoodjobs"
    if "google" in combined and ("htidocid" in combined or "htl;jobs" in combined or "jobs-noreply@google" in combined):
        return "google_jobs"
    return "email"


def _unwrap_redirect_url(url: str) -> str:
    """Unwrap common email click-tracking redirects (including google.com/url) up to 2 hops."""
    current = url
    for _ in range(2):
        parsed = urlparse(current)
        qs = parse_qs(parsed.query)
        next_url = ""
        for key in ("url", "u", "redirect", "target", "dest", "q"):
            if qs.get(key):
                candidate = unquote(qs[key][0])
                if candidate.startswith("http"):
                    next_url = candidate
                    break
        if not next_url or next_url == current:
            break
        current = next_url
    return current


def _classify_job_url(url: str) -> tuple[str, str, str] | None:
    lower = url.lower()
    if "jobsdb.com" in lower:
        m = _JOBSDB_ID_RE.search(url)
        if m:
            job_id = m.group(1)
            return "jobsdb", job_id, f"https://hk.jobsdb.com/job/{job_id}"
    if "linkedin.com" in lower:
        m = _LINKEDIN_ID_RE.search(url)
        if m:
            job_id = m.group(1) or m.group(2)
            return "linkedin", job_id, f"https://www.linkedin.com/jobs/view/{job_id}/"
    if "ctgoodjobs.hk" in lower:
        m = _CT_ID_RE.search(url)
        if m:
            job_id = m.group(1) or m.group(2)
            return "ctgoodjobs", job_id, url.split("?")[0]
        if "/job/" in lower:
            job_id = hashlib.sha1(url.split("?")[0].encode("utf-8")).hexdigest()[:12]
            return "ctgoodjobs", job_id, url.split("?")[0]
    if "google." in lower and ("htidocid=" in lower or "htl;jobs" in lower or "htivrt=jobs" in lower):
        m = _GOOGLE_JOBS_ID_RE.search(url)
        if m:
            raw_id = unquote(m.group(1)).strip()
            job_id = (
                raw_id
                if len(raw_id) <= 80 and not any(ch.isspace() for ch in raw_id)
                else "gj_" + hashlib.sha1(raw_id.encode("utf-8")).hexdigest()[:20]
            )
            return "google_jobs", job_id, url
        job_id = "gj_" + hashlib.sha1(url.encode("utf-8")).hexdigest()[:20]
        return "google_jobs", job_id, url
    return None


def _is_boilerplate_link_text(title: str) -> bool:
    lower = title.lower()
    return lower in {
        "view job",
        "apply now",
        "see all jobs",
        "see more jobs",
        "view more jobs",
        "unsubscribe",
        "manage alerts",
        "manage your job alerts",
        "turn off alerts",
        "jobsdb",
        "linkedin",
        "ctgoodjobs",
        "google",
        "google jobs",
        "learn more",
    }


def _extract_context_near_anchor(anchor: Any, title: str) -> tuple[str, str, str]:
    parent = anchor.find_parent(["tr", "td", "div", "li", "article"]) or anchor.parent
    if parent is None:
        return "", "Hong Kong", ""
    text = parent.get_text("\n", strip=True)
    lines = [" ".join(ln.split()).strip() for ln in text.splitlines() if ln.strip()]
    filtered = [ln for ln in lines if ln != title and "view job" not in ln.lower()]
    company = filtered[0] if filtered else ""
    location = "Hong Kong"
    for ln in filtered[1:4]:
        if any(tok in ln.lower() for tok in ("hong kong", "central", "kowloon", "quarry bay", "hybrid", "remote")):
            location = ln
            break
    snippet = " | ".join(filtered[:5])
    return company, location, snippet
