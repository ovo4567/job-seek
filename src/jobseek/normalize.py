"""Text normalization, fingerprinting, YOE extraction, and relative date parsing."""

from __future__ import annotations

import hashlib
import re
from datetime import UTC, datetime, timedelta, timezone
from difflib import SequenceMatcher
from html import unescape

from bs4 import BeautifulSoup

HK_TZ = timezone(timedelta(hours=8))

_LEGAL_SUFFIX_RE = re.compile(
    r"\b(?:limited|ltd\.?|inc\.?|incorporated|corp\.?|corporation|llc|llp|plc|"
    r"pte\.?|gmbh|co\.?|company|group|holdings?|hong kong|hk|asia pacific|apac)\b",
    re.IGNORECASE,
)

_PARENS_TAG_RE = re.compile(
    r"\s*[\(\[\{][^)\]\}]*(?:contract|urgent|fresh grad|graduate|immediate|"
    r"ref[:\s]|hk|hong kong|hybrid|remote|full[- ]?time|part[- ]?time|perm|"
    r"months?|yr|year|welcome|multiple)[^)\]\}]*[\)\]\}]",
    re.IGNORECASE,
)

_TRAILING_PROMO_RE = re.compile(
    r"\s*[-–|/:]\s*(?:fresh grad(?:uate)?s?\s*welcome|immediate(?:\s+available)?|"
    r"urgent|up to.*|hk\$?[\d,k]+.*|contract|permanent|hybrid)\s*$",
    re.IGNORECASE,
)

_WHITESPACE_RE = re.compile(r"\s+")
_PUNCT_RE = re.compile(r"[^\w\s+#/]")

_YOE_RANGE_RE = re.compile(
    r"(?:minimum|min\.?|at least|with|around|requires?)?\s*"
    r"(\d{1,2}(?:\.\d+)?)\s*(?:[-–~]|to)\s*(\d{1,2}(?:\.\d+)?)\s*\+?\s*"
    r"(?:years?|yrs?)(?:\s+of)?(?:\s+relevant|\s+related|\s+working)?\s*(?:experience|exp\.?)?",
    re.IGNORECASE,
)

_YOE_SINGLE_RE = re.compile(
    r"(?:minimum|min\.?|at least|over|more than|with)?\s*"
    r"(\d{1,2}(?:\.\d+)?)\s*\+?\s*(?:years?|yrs?)(?:\s+of)?(?:\s+relevant|\s+related|\s+working)?\s*"
    r"(?:experience|exp\.?)",
    re.IGNORECASE,
)

_FRESH_GRAD_RE = re.compile(
    r"\b(?:fresh grad(?:uate)?s?(?:\s+are)?\s+welcome|entry[- ]level|no experience required|"
    r"0\s*[-–]\s*[12]\s*years?|graduate trainee|management trainee|"
    r"graduate program(?:me)?|graduate scheme|fresh graduate|recent graduate|"
    r"new graduate|campus hire)\b",
    re.IGNORECASE,
)

_REL_TIME_RE = re.compile(
    r"(\d+)\s*\+?\s*(minute|min|hour|hr|day|week|wk|month|mo)s?\s*ago",
    re.IGNORECASE,
)

_SINGULAR_REL_RE = re.compile(
    r"\b(?:a|an)\s+(minute|min|hour|hr|day|week|wk|month|mo)\s+ago\b",
    re.IGNORECASE,
)

_COMPACT_REL_RE = re.compile(r"^(\d+)\s*([mhdw])(?:\s*ago)?$", re.IGNORECASE)


def html_to_clean_text(raw: str) -> str:
    """Convert HTML or messy whitespace text into readable normalized paragraphs."""
    if not raw:
        return ""
    if "<" in raw and ">" in raw:
        soup = BeautifulSoup(raw, "lxml")
        for tag in soup(["script", "style", "noscript"]):
            tag.decompose()
        for br in soup.find_all(["br", "p", "li", "div", "h1", "h2", "h3", "h4"]):
            br.append("\n")
        text = soup.get_text(" ", strip=False)
    else:
        text = unescape(raw)

    lines: list[str] = []
    for line in text.splitlines():
        cleaned = _WHITESPACE_RE.sub(" ", line).strip()
        if cleaned:
            lines.append(cleaned)
    return "\n".join(lines)


def clean_title_display(title: str) -> str:
    """Strip inline HTML highlight tags, collapse whitespace, and trim glued 'New' badges."""
    no_tags = re.sub(r"</?(?:strong|em|b|i|span|mark)\b[^>]*>", "", unescape(title or ""), flags=re.IGNORECASE)
    cleaned = _WHITESPACE_RE.sub(" ", no_tags).strip()
    return re.sub(r"(?<=[a-z0-9\)\]])New$", "", cleaned).strip()


def normalize_company(company: str) -> str:
    """Normalize company name for cross-platform matching."""
    text = unescape(company or "").lower().strip()
    text = re.sub(r"\([^)]*\)|\[[^\]]*\]", " ", text)
    text = text.replace("&", " and ")
    text = _LEGAL_SUFFIX_RE.sub(" ", text)
    text = re.sub(r"[^a-z0-9\u4e00-\u9fff]+", " ", text)
    return _WHITESPACE_RE.sub(" ", text).strip()


def normalize_title(title: str) -> str:
    """Normalize job title while keeping meaningful role/seniority qualifiers."""
    text = unescape(title or "").lower().strip()
    text = _PARENS_TAG_RE.sub(" ", text)
    text = _TRAILING_PROMO_RE.sub("", text)
    text = text.replace("/", " ").replace("&", " and ")
    text = re.sub(r"[^a-z0-9\u4e00-\u9fff+#]+", " ", text)
    return _WHITESPACE_RE.sub(" ", text).strip()


def build_canonical_key(normalized_company: str, normalized_title: str) -> str:
    """Construct a deterministic canonical key for company + title pairs."""
    comp = normalized_company or "unknown"
    title = normalized_title or "untitled"
    slug = f"{comp}::{title}"
    if len(slug) <= 120:
        return slug
    digest = hashlib.sha256(slug.encode("utf-8")).hexdigest()[:16]
    return f"{slug[:96]}::{digest}"


def compute_content_hash(
    title: str,
    company: str,
    location: str,
    salary_text: str,
    description_text: str,
) -> str:
    """Hash core substantive job fields to detect edits vs identical refreshes."""
    payload = "\n".join(
        [
            _WHITESPACE_RE.sub(" ", (title or "").strip().lower()),
            normalize_company(company),
            _WHITESPACE_RE.sub(" ", (location or "").strip().lower()),
            _WHITESPACE_RE.sub(" ", (salary_text or "").strip().lower()),
            _WHITESPACE_RE.sub(" ", (description_text or "").strip().lower()),
        ]
    )
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def token_set(text: str) -> set[str]:
    """Return meaningful alphanumeric tokens for similarity checks."""
    cleaned = _PUNCT_RE.sub(" ", (text or "").lower())
    return {tok for tok in cleaned.split() if len(tok) > 1}


def text_similarity(a: str, b: str) -> float:
    """Compute blended Jaccard + SequenceMatcher similarity in [0, 1]."""
    a_norm = _WHITESPACE_RE.sub(" ", (a or "").lower().strip())
    b_norm = _WHITESPACE_RE.sub(" ", (b or "").lower().strip())
    if not a_norm or not b_norm:
        return 0.0
    if a_norm == b_norm:
        return 1.0

    toks_a = token_set(a_norm)
    toks_b = token_set(b_norm)
    jaccard = len(toks_a & toks_b) / len(toks_a | toks_b) if (toks_a and toks_b) else 0.0
    seq = SequenceMatcher(None, a_norm[:1800], b_norm[:1800]).ratio()
    return 0.55 * jaccard + 0.45 * seq


def extract_yoe(title: str, description: str) -> tuple[float | None, float | None]:
    """Extract (min_yoe, max_yoe) years of experience from title and description."""
    combined = f"{title or ''}\n{description or ''}"
    ranges: list[tuple[float, float]] = []

    for match in _YOE_RANGE_RE.finditer(combined):
        lo, hi = float(match.group(1)), float(match.group(2))
        if 0 <= lo <= hi <= 25:
            ranges.append((lo, hi))

    if ranges:
        # Take the lowest explicit requirement if multiple are mentioned, e.g. "2-4 yrs (or 1 yr for PhD)"
        best = min(ranges, key=lambda pair: (pair[0], pair[1]))
        return best[0], best[1]

    singles: list[float] = []
    for match in _YOE_SINGLE_RE.finditer(combined):
        val = float(match.group(1))
        if 0 <= val <= 25:
            singles.append(val)

    if singles:
        min_val = min(singles)
        return min_val, None

    if _FRESH_GRAD_RE.search(combined):
        return 0.0, 1.0

    return None, None


def detect_work_mode(text: str) -> str:
    """Infer work mode (Hybrid / Remote / Onsite) from title + JD text."""
    lower = (text or "").lower()
    if re.search(r"\bhybrid\b|\bwork from home\b|\bwfh\b", lower):
        return "Hybrid"
    if re.search(r"\bfully remote\b|\b100% remote\b|\bremote work\b", lower):
        return "Remote"
    if re.search(r"\bon[- ]?site\b|\bin[- ]?office\b", lower):
        return "Onsite"
    return ""


def detect_employment_type(title: str, description: str, explicit: str = "") -> str:
    """Infer employment type such as Permanent, Contract, or Part-Time."""
    if explicit.strip():
        return explicit.strip()
    combined = f"{title} {description[:500]}".lower()
    if re.search(r"\bcontract\b|\bsecondment\b|\b\d+[- ]month\b", combined):
        return "Contract"
    if re.search(r"\bpart[- ]time\b", combined):
        return "Part-Time"
    if re.search(r"\bpermanent\b|\bfull[- ]time\b", combined):
        return "Permanent"
    return ""


def parse_posted_datetime(
    raw_value: str | datetime | None,
    *,
    now: datetime | None = None,
) -> datetime | None:
    """Parse ISO strings, HK date formats, or relative labels like '2 days ago'."""
    if raw_value is None:
        return None
    if isinstance(raw_value, datetime):
        return raw_value if raw_value.tzinfo else raw_value.replace(tzinfo=UTC)

    text = str(raw_value).strip()
    if not text:
        return None

    ref = now or datetime.now(UTC)
    lower = text.lower()

    if any(tok in lower for tok in ("just now", "just posted", "today", "new")):
        return ref
    if "yesterday" in lower:
        return ref - timedelta(days=1)

    rel_match = _REL_TIME_RE.search(lower)
    if rel_match:
        qty = int(rel_match.group(1))
        unit = rel_match.group(2).lower()
        return _subtract_unit(ref, qty, unit)

    singular_match = _SINGULAR_REL_RE.search(lower)
    if singular_match:
        unit = singular_match.group(1).lower()
        return _subtract_unit(ref, 1, unit)

    compact_match = _COMPACT_REL_RE.match(lower)
    if compact_match:
        qty = int(compact_match.group(1))
        unit = compact_match.group(2).lower()
        return _subtract_unit(ref, qty, unit)

    # Try ISO format first
    iso_candidate = text.replace("Z", "+00:00")
    try:
        parsed = datetime.fromisoformat(iso_candidate)
        return parsed if parsed.tzinfo else parsed.replace(tzinfo=HK_TZ)
    except ValueError:
        pass

    # Common date formats used on HK boards & enterprise ATS (e.g. EY SuccessFactors UTC)
    for fmt in (
        "%Y-%m-%d",
        "%d %b %Y",
        "%d %B %Y",
        "%b %d, %Y",
        "%d/%m/%Y",
        "%Y/%m/%d",
    ):
        try:
            parsed = datetime.strptime(text, fmt)
            return parsed.replace(tzinfo=HK_TZ)
        except ValueError:
            continue

    try:
        parsed = datetime.strptime(text, "%a %b %d %H:%M:%S UTC %Y")
        return parsed.replace(tzinfo=UTC)
    except ValueError:
        pass

    return None


def _subtract_unit(ref: datetime, qty: int, unit: str) -> datetime:
    if unit.startswith("m") and unit not in ("month", "mo"):
        return ref - timedelta(minutes=qty)
    if unit.startswith("h"):
        return ref - timedelta(hours=qty)
    if unit.startswith("d"):
        return ref - timedelta(days=qty)
    if unit.startswith("w"):
        return ref - timedelta(weeks=qty)
    if unit in ("month", "mo"):
        return ref - timedelta(days=qty * 30)
    return ref
