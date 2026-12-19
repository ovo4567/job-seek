"""Browser bookmarklet generator and captured payload normalizer."""

from __future__ import annotations

import hashlib
import re
from urllib.parse import quote, quote_plus, unquote

from pydantic import BaseModel, Field

from jobseek.config import ProfileConfig
from jobseek.models import RawJobPosting
from jobseek.normalize import parse_posted_datetime

GOOGLE_JOBS_SEARCH_BASE = "https://www.google.com/search"

_JOBSDB_ID_RE = re.compile(r"/job/(\d+)")
_LINKEDIN_ID_RE = re.compile(r"/jobs/view/(?:[^/]*-)?(\d{6,})|currentJobId=(\d{6,})")
_CT_ID_RE = re.compile(r"/job/[^/]*?(\d{5,})|job_id=(\d+)")
_GOOGLE_JOBS_ID_RE = re.compile(r"htidocid=([^&#\s]+)", re.IGNORECASE)
_DELOITTE_ID_RE = re.compile(r"[?&]postId=([a-zA-Z0-9]+)")
_EY_ID_RE = re.compile(r"/(\d{6,})(?:/|$)")
_MOKA_ID_RE = re.compile(r"(?:/jobs/|jobId=)([a-zA-Z0-9_-]+)")


class BrowserCapturedJob(BaseModel):
    """Single job card extracted from an active browser tab."""

    source: str = ""
    source_job_id: str = ""
    url: str
    title: str
    company: str = "Unknown Company"
    location: str = "Hong Kong"
    description: str = ""
    salary_text: str = ""
    posted_label: str = ""
    query_track_hint: str = ""


class BrowserIngestPayload(BaseModel):
    """Payload posted by the browser bookmarklet or pasted from clipboard."""

    page_url: str = ""
    jobs: list[BrowserCapturedJob] = Field(default_factory=list)


def normalize_browser_payload(payload: BrowserIngestPayload) -> list[RawJobPosting]:
    """Convert browser-captured cards into normalized RawJobPosting objects."""
    postings: list[RawJobPosting] = []
    seen: set[tuple[str, str]] = set()

    for item in payload.jobs:
        title = item.title.strip()
        url = item.url.strip()
        if not title or not url:
            continue

        inferred = _infer_source_from_url(url)
        if inferred == "manual" and payload.page_url:
            inferred = _infer_source_from_url(payload.page_url)
        source = item.source.strip().lower() or inferred
        job_id = item.source_job_id.strip() or _infer_job_id(source, url, title)
        if (source, job_id) in seen:
            continue
        seen.add((source, job_id))

        company_clean = item.company.strip() or _infer_big4_company(url, payload.page_url) or "Confidential"
        postings.append(
            RawJobPosting(
                source=source,
                source_job_id=job_id,
                url=url.split("?")[0] if source in ("jobsdb", "linkedin") else url,
                title=title,
                company=company_clean,
                location=item.location.strip() or "Hong Kong",
                description=item.description.strip(),
                salary_text=item.salary_text.strip(),
                posted_at=parse_posted_datetime(item.posted_label),
                posted_label=item.posted_label.strip(),
                query_track_hint=item.query_track_hint.strip(),
            )
        )
    return postings


def build_bookmarklet_code(server_origin: str = "http://127.0.0.1:8000") -> str:
    """Generate a single-line bookmarklet that extracts visible jobs on JobsDB/LinkedIn/CTgoodjobs/Google Jobs."""
    endpoint = f"{server_origin.rstrip('/')}/api/ingest/browser"
    js = f"""(async()=>{{
const u=location.href,jobs=[];
const add=(s,id,url,t,c,l,d,sal,p)=>{{if(t&&url)jobs.push({{source:s,source_job_id:id||'',url,title:t.trim(),company:(c||'').trim(),location:(l||'Hong Kong').trim(),description:(d||'').trim(),salary_text:(sal||'').trim(),posted_label:(p||'').trim()}})}};
if(u.includes('jobsdb.com')){{
  document.querySelectorAll('article[data-job-id],[data-automation="normalJob"],[data-testid="job-card"]').forEach(el=>{{
    const a=el.querySelector('a[data-automation="jobTitle"]')||el.querySelector('a[href*="/job/"]:not([aria-hidden="true"])');
    const c=el.querySelector('[data-automation="jobCompany"],[data-testid="company-name"]');
    const l=el.querySelector('[data-automation="jobLocation"],[data-testid="job-location"]');
    const s=el.querySelector('[data-automation="jobSalary"],[data-testid="job-salary"]');
    const p=el.querySelector('[data-automation="jobListingDate"],time');
    const d=el.querySelector('[data-automation="jobShortDescription"],[data-testid="job-snippet"]');
    if(a)add('jobsdb',el.getAttribute('data-job-id'),a.href,a.innerText,c?.innerText,l?.innerText,d?.innerText,s?.innerText,p?.innerText);
  }});
}}else if(u.includes('linkedin.com')){{
  document.querySelectorAll('li[data-occludable-job-id],.job-card-container,.base-card').forEach(el=>{{
    const a=el.querySelector('a.job-card-list__title--link')||el.querySelector('a.base-card__full-link')||el.querySelector('a[href*="/jobs/view/"]');
    const c=el.querySelector('.artdeco-entity-lockup__subtitle,.base-search-card__subtitle');
    const l=el.querySelector('.job-card-container__metadata-wrapper,.job-search-card__location');
    const p=el.querySelector('time');
    if(a)add('linkedin',el.getAttribute('data-occludable-job-id'),a.href,a.innerText,c?.innerText,l?.innerText,'','',p?.innerText);
  }});
  const detailTitle=document.querySelector('.job-details-jobs-unified-top-card__job-title,h1');
  const detailDesc=document.querySelector('#job-details,.jobs-description__content');
  if(detailTitle&&detailDesc&&jobs.length){{const active=jobs.find(j=>u.includes(j.source_job_id))||jobs[0];active.description=detailDesc.innerText;}}
}}else if(u.includes('ctgoodjobs.hk')){{
  document.querySelectorAll('article.job-card,.job-item,.job-list-item,[data-job-id]').forEach(el=>{{
    const a=el.querySelector('a[href*="/job/"]')||el.querySelector('h2 a,h3 a');
    const c=el.querySelector('.company-name,.job-company');
    const l=el.querySelector('.job-location,.location');
    const p=el.querySelector('.post-date,.job-date,time');
    const d=el.querySelector('.job-summary,.job-desc');
    if(a)add('ctgoodjobs',el.getAttribute('data-job-id'),a.href,a.innerText,c?.innerText,l?.innerText,d?.innerText,'',p?.innerText);
  }});
  if(!jobs.length){{
    document.querySelectorAll('script[type="application/ld+json"]').forEach(sc=>{{
      try{{const ld=JSON.parse(sc.textContent);if(ld['@type']==='ItemList'&&Array.isArray(ld.itemListElement))ld.itemListElement.forEach(it=>add('ctgoodjobs','',it.url,it.name,'','Hong Kong','','',''));}}catch(_e){{}}
    }});
  }}
}}else if(u.includes('google.')&&(u.includes('htl;jobs')||u.includes('htidocid')||u.includes('htivrt=jobs'))){{
  const cards=document.querySelectorAll('div.EimVGf,li.iFjolb,div.PwjeAc,div[data-encoded-attraction],[role="treeitem"]');
  const seenG=new Set();
  cards.forEach(el=>{{
    const tEl=el.querySelector('.tNxQIb,.BjJfJf,[role="heading"],h2,h3');
    const t=tEl?tEl.innerText.trim():'';
    if(!t||t.length<2)return;
    const cEl=el.querySelector('.vNEEBe,.a3jPc,.wHYlTd.MKCbgd');
    const lEl=el.querySelector('.Qk80Jf,.FqK3wc');
    const pEl=el.querySelector('span[aria-label*="ago"],span[aria-label*="Today"],span[aria-label*="today"],.SuWscb');
    const sEl=el.querySelector('span[aria-label*="Salary"],span[aria-label*="HK$"],span[aria-label*="$"]');
    const lnk=el.querySelector('a[href*="htidocid"],a[href^="http"]');
    const share=el.getAttribute('data-share-url')||el.querySelector('[data-share-url]')?.getAttribute('data-share-url')||'';
    const rawUrl=share||(lnk?lnk.href:'')||u;
    const idM=rawUrl.match(/htidocid=([^&#]+)/i);
    const id=idM?decodeURIComponent(idM[1]):'';
    const comp=cEl?cEl.innerText.trim():'';
    const key=(id||(t+'::'+comp)).toLowerCase();
    if(seenG.has(key))return;
    seenG.add(key);
    const posted=pEl?(pEl.getAttribute('aria-label')||pEl.innerText):'';
    const sal=sEl?(sEl.getAttribute('aria-label')||sEl.innerText):'';
    add('google_jobs',id,rawUrl,t,comp,lEl?lEl.innerText.trim():'Hong Kong','',sal,posted);
  }});
  const dPane=document.querySelector('#gws-plugins-horizon-jobs__job_details_page,div.whazf,div.pE8vnd');
  if(dPane){{
    const dTitle=(dPane.querySelector('h2.KLsYvd,h1,h2,[role="heading"]')?.innerText||'').trim();
    const dComp=(dPane.querySelector('.nJlQNd,.vNEEBe,.a3jPc')?.innerText||'').trim();
    const dDesc=(dPane.querySelector('.HBvzbc,.YgLbBe,[data-attrid*="description"]')?.innerText||'').trim();
    const applyA=Array.from(dPane.querySelectorAll('a[href^="http"]')).find(a=>!a.href.includes('google.'));
    const curIdM=u.match(/htidocid=([^&#]+)/i);
    const curId=curIdM?decodeURIComponent(curIdM[1]):'';
    const match=jobs.find(j=>(curId&&j.source_job_id===curId)||(dTitle&&j.title.toLowerCase()===dTitle.toLowerCase()));
    if(match){{if(dDesc)match.description=dDesc;if(applyA)match.url=applyA.href;if(dComp&&!match.company)match.company=dComp;}}
    else if(dTitle){{add('google_jobs',curId,applyA?applyA.href:u,dTitle,dComp,'Hong Kong',dDesc,'','');}}
  }}
}}else if(u.includes('careers.ey.com')){{
  document.querySelectorAll('tr.data-row').forEach(el=>{{
    const a=el.querySelector('a.jobTitle-link');
    const l=el.querySelector('.jobLocation');
    const d=el.querySelector('.jobDate');
    if(a)add('big4','',a.href,a.innerText,'EY',l?.innerText||'Hong Kong','','',d?.innerText);
  }});
  if(!jobs.length){{
    const t=document.querySelector('h1,.jobTitle');
    const desc=document.querySelector('.jobdescription,[itemprop="description"]');
    if(t&&desc)add('big4','',u,t.innerText,'EY','Hong Kong',desc.innerText,'','');
  }}
}}else if(u.includes('ehjobs.deloitte.com.cn')){{
  document.querySelectorAll('a[href*="postId="],[class*="position-item"],[class*="job-item"],li').forEach(el=>{{
    const a=el.tagName==='A'?el:el.querySelector('a[href*="postId="]');
    const t=el.querySelector('[class*="title"],[class*="name"]')||a;
    if(a&&t&&t.innerText.trim().length>2)add('big4','',a.href,t.innerText,'Deloitte','Hong Kong','','','');
  }});
  if(!jobs.length){{
    const t=document.querySelector('h1,h2,[class*="postName"],[class*="title"]');
    const desc=document.querySelector('[class*="workContent"],[class*="detail"],main');
    if(t&&desc)add('big4','',u,t.innerText,'Deloitte','Hong Kong',desc.innerText,'','');
  }}
}}else if(u.includes('mokahr.com')){{
  document.querySelectorAll('a[href*="/job"],[class*="job-item"],[class*="position-item"],[class*="list-item"]').forEach(el=>{{
    const a=el.tagName==='A'?el:el.querySelector('a[href]');
    const t=el.querySelector('[class*="title"],[class*="name"],h3,h4')||a;
    const comp=u.toLowerCase().includes('kpmg')?'KPMG':'';
    const txt=(t?.innerText||'').trim();
    if(txt.length>2&&txt.length<140)add('big4','',a?a.href:u,txt,comp,'Hong Kong','','','');
  }});
  if(!jobs.length){{
    const t=document.querySelector('h1,h2,[class*="job-title"],[class*="position-title"]');
    const desc=document.querySelector('[class*="job-detail"],[class*="description"],main');
    const comp=u.toLowerCase().includes('kpmg')?'KPMG':'';
    if(t&&desc)add('big4','',u,t.innerText,comp,'Hong Kong',desc.innerText,'','');
  }}
}}else if(u.includes('pwchk.com')||u.includes('pwccn.com')||u.includes('myworkdayjobs.com')){{
  const comp=u.toLowerCase().includes('pwc')?'PwC':'';
  document.querySelectorAll('li[class*="css-"],[data-automation-id="compositeContainer"],a[href*="/job/"],a[href*="myworkdayjobs"]').forEach(el=>{{
    const a=el.tagName==='A'?el:(el.querySelector('[data-automation-id="jobTitle"]')||el.querySelector('a[href*="/job/"]'));
    const l=el.querySelector('[data-automation-id="locations"],dd');
    const p=el.querySelector('[data-automation-id="postedOn"]');
    if(a&&a.innerText.trim().length>2)add('big4','',a.href,a.innerText,comp,l?.innerText||'Hong Kong','','',p?.innerText);
  }});
  if(!jobs.length){{
    const t=document.querySelector('[data-automation-id="jobPostingHeader"],h1');
    const desc=document.querySelector('[data-automation-id="jobPostingDescription"],main');
    if(t&&desc)add('big4','',u,t.innerText,comp,'Hong Kong',desc.innerText,'','');
  }}
}}
if(!jobs.length){{alert('JobSeek: No job cards found on this page.');return;}}
const payload=JSON.stringify({{page_url:u,jobs}});
try{{
  const r=await fetch('{endpoint}',{{method:'POST',headers:{{'Content-Type':'application/json'}},body:payload}});
  if(!r.ok)throw new Error(r.status);
  const res=await r.json();
  alert('JobSeek imported '+jobs.length+' jobs ('+(res.new||0)+' new, '+(res.repost||0)+' reposts).');
}}catch(e){{
  await navigator.clipboard.writeText(payload);
  alert('JobSeek copied '+jobs.length+' jobs to clipboard! Open JobSeek -> Import -> Paste Capture.');
}}
}})();"""
    compact = re.sub(r"\n\s*", "", js)
    return "javascript:" + compact


def build_google_jobs_search_url(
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


def build_google_jobs_quick_launch_links(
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
                "url": build_google_jobs_search_url(
                    q_text,
                    location=location,
                    hl=hl,
                    gl=gl,
                ),
            }
        )
    return links


def build_big4_quick_launch_links() -> list[dict[str, str]]:
    """Generate 1-click links to official Big 4 Hong Kong career portals."""
    return [
        {
            "firm": "Deloitte HK",
            "mode": "Live + Bookmarklet",
            "url": "https://ehjobs.deloitte.com.cn/SU649e304a6a9f0ef690533e9a/pb/index.html#/",
        },
        {
            "firm": "EY HK",
            "mode": "Live + Bookmarklet",
            "url": "https://careers.ey.com/ey/search/?q=&locationsearch=Hong+Kong&sortColumn=referencedate&sortDirection=desc",
        },
        {
            "firm": "KPMG HK (MokaHR)",
            "mode": "Bookmarklet",
            "url": "https://app.mokahr.com/social-recruitment/kpmg/74216#/jobs",
        },
        {
            "firm": "PwC HK Experienced",
            "mode": "Bookmarklet",
            "url": "https://www.pwccn.com/en/careers/experienced-jobs.html",
        },
    ]


def _infer_big4_company(url: str, page_url: str = "") -> str:
    combined = f"{url} {page_url}".lower()
    if "deloitte" in combined:
        return "Deloitte"
    if "careers.ey.com" in combined or "/ey/" in combined:
        return "EY"
    if "kpmg" in combined:
        return "KPMG"
    if "pwc" in combined:
        return "PwC"
    return ""


def _infer_source_from_url(url: str) -> str:
    lower = url.lower()
    if "jobsdb.com" in lower:
        return "jobsdb"
    if "linkedin.com" in lower:
        return "linkedin"
    if "ctgoodjobs.hk" in lower:
        return "ctgoodjobs"
    if "google." in lower and ("htl;jobs" in lower or "htidocid=" in lower or "htivrt=jobs" in lower):
        return "google_jobs"
    if (
        "ehjobs.deloitte.com.cn" in lower
        or "careers.ey.com" in lower
        or ("mokahr.com" in lower and "kpmg" in lower)
        or "pwchk.com" in lower
        or "pwccn.com" in lower
        or "pwc.wd3.myworkdayjobs.com" in lower
    ):
        return "big4"
    return "manual"


def _infer_job_id(source: str, url: str, title: str) -> str:
    if source == "jobsdb":
        m = _JOBSDB_ID_RE.search(url)
        if m:
            return m.group(1)
    elif source == "linkedin":
        m = _LINKEDIN_ID_RE.search(url)
        if m:
            return m.group(1) or m.group(2)
    elif source == "ctgoodjobs":
        m = _CT_ID_RE.search(url)
        if m:
            return m.group(1) or m.group(2)
    elif source == "google_jobs":
        m = _GOOGLE_JOBS_ID_RE.search(url)
        if m:
            raw_id = unquote(m.group(1)).strip()
            if len(raw_id) <= 80 and not any(ch.isspace() for ch in raw_id):
                return raw_id
            return "gj_" + hashlib.sha1(raw_id.encode("utf-8")).hexdigest()[:20]
    elif source == "big4":
        lower = url.lower()
        if "deloitte" in lower:
            m = _DELOITTE_ID_RE.search(url)
            if m:
                return f"deloitte:{m.group(1)}"
        if "careers.ey.com" in lower:
            m = _EY_ID_RE.search(url)
            if m:
                return f"ey:{m.group(1)}"
        if "kpmg" in lower:
            m = _MOKA_ID_RE.search(url)
            if m:
                return f"kpmg:{m.group(1)}"
        if "pwc" in lower:
            return "pwc:" + hashlib.sha1(f"{url}::{title}".encode()).hexdigest()[:12]
    return hashlib.sha1(f"{url}::{title}".encode()).hexdigest()[:12]
