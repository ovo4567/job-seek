"""Tests for JobsDB, CTgoodjobs, LinkedIn, Email Alert, and Browser Capture parsers."""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from email.message import EmailMessage

import httpx
import pytest

from jobseek.config import (
    ATSWatchlistEntry,
    ProfileConfig,
    SearchQueryConfig,
    default_project_root,
    load_profile,
)
from jobseek.connectors.ats_watchlist import ATSWatchlistConnector
from jobseek.connectors.base import looks_like_anti_bot_or_gate
from jobseek.connectors.big4 import Big4Connector
from jobseek.connectors.browser_ingest import (
    BrowserCapturedJob,
    BrowserIngestPayload,
    build_big4_quick_launch_links,
    build_bookmarklet_code,
    build_google_jobs_quick_launch_links,
    normalize_browser_payload,
)
from jobseek.connectors.ctgoodjobs import CTgoodjobsConnector
from jobseek.connectors.email_parser import parse_eml_bytes
from jobseek.connectors.jobsdb import JobsDBConnector
from jobseek.connectors.linkedin import LinkedInConnector
from jobseek.models import RawJobPosting


def test_jobsdb_seek_redux_and_dom_parsing() -> None:
    assert (
        JobsDBConnector.build_search_url("data analyst")
        == "https://hk.jobsdb.com/data-analyst-jobs?sortmode=ListedDate"
    )
    redux_payload = {
        "results": {
            "results": {
                "jobs": [
                    {
                        "id": "81234567",
                        "title": "Data Analyst (GenAI)",
                        "advertiser": {"description": "DBS Bank (Hong Kong) Limited"},
                        "locations": [{"label": "Central"}],
                        "salaryLabel": "HK$30,000 - HK$38,000",
                        "workTypes": ["Full time"],
                        "workArrangements": {"data": [{"label": {"text": "Hybrid"}}]},
                        "listingDate": "2026-12-06T08:00:00Z",
                        "teaser": "Build SQL and Python analytics pipelines.",
                        "bulletPoints": ["Tableau dashboards", "LLM evaluation"],
                    }
                ]
            }
        }
    }
    # Simulate multiple window.* assignments inside one <script> tag as live JobsDB does
    html = (
        f"<html><script>window.SEEK_REDUX_DATA = {json.dumps(redux_payload)};\n"
        f'window.SEEK_APP_CONFIG = {{"ok": true}};</script></html>'
    )
    jobs = JobsDBConnector.parse_search_html(html, query_track_hint="Analyst")
    assert len(jobs) == 1
    assert jobs[0].source == "jobsdb"
    assert jobs[0].source_job_id == "81234567"
    assert jobs[0].company == "DBS Bank (Hong Kong) Limited"
    assert jobs[0].work_mode == "Hybrid"
    assert jobs[0].employment_type == "Full time"
    assert "LLM evaluation" in jobs[0].description

    dom_html = """
    <article data-job-id="99887766">
      <a data-automation="jobTitle" href="/job/99887766?ref=1">AI Engineer</a>
      <span data-automation="jobCompany">ZA Bank</span>
      <span data-automation="jobLocation">Quarry Bay</span>
      <time datetime="2026-12-07">Today</time>
    </article>
    """
    dom_jobs = JobsDBConnector.parse_search_html(dom_html)
    assert len(dom_jobs) == 1
    assert dom_jobs[0].source_job_id == "99887766"
    assert dom_jobs[0].url == "https://hk.jobsdb.com/job/99887766"


def test_ctgoodjobs_and_linkedin_parsers_and_gate_detection() -> None:
    ct_html = """
    <article class="job-card" data-job-id="554433">
      <h2><a href="/job/data-scientist-554433">Data Scientist</a></h2>
      <div class="company-name">QBE Hong Kong</div>
      <div class="job-location">Wan Chai</div>
      <div class="post-date">1 day ago</div>
      <p class="job-summary">Python, SQL, LightGBM</p>
    </article>
    """
    ct_jobs = CTgoodjobsConnector.parse_search_html(ct_html, query_track_hint="Data")
    assert len(ct_jobs) == 1
    assert ct_jobs[0].source == "ctgoodjobs"
    assert ct_jobs[0].source_job_id == "554433"

    li_html = """
    <ul>
      <li>
        <div class="base-card" data-entity-urn="urn:li:jobPosting:4123456789">
          <a class="base-card__full-link" href="https://www.linkedin.com/jobs/view/ai-engineer-at-bank-4123456789?trk=abc"></a>
          <h3 class="base-search-card__title">AI Engineer</h3>
          <h4 class="base-search-card__subtitle">HK Express</h4>
          <span class="job-search-card__location">Hong Kong</span>
          <time datetime="2026-12-06">1 day ago</time>
        </div>
      </li>
    </ul>
    """
    li_jobs = LinkedInConnector.parse_search_html(li_html, query_track_hint="AI / ML")
    assert len(li_jobs) == 1
    assert li_jobs[0].source == "linkedin"
    assert li_jobs[0].source_job_id == "4123456789"
    assert li_jobs[0].company == "HK Express"

    assert looks_like_anti_bot_or_gate(429, "Too many requests") == "rate_limited"
    assert looks_like_anti_bot_or_gate(403, "Just a moment... cf-browser-verification") == "blocked"
    assert looks_like_anti_bot_or_gate(200, "Sign in to view LinkedIn") == "auth_gated"
    assert looks_like_anti_bot_or_gate(200, "<html>Normal job page</html>") is None


def test_ctgoodjobs_next_f_and_linkedin_batching() -> None:
    payload = {
        "previewJobs": {
            "currentJobId": "10357013-1",
            "jobs": [
                {
                    "jobId": "10357013",
                    "jobTitle": "AI Engineer",
                    "url": "https://jobs.ctgoodjobs.hk/job/10357013/ai-engineer",
                    "companyName": "HK FinTech Co",
                    "publishTime": {"display": "2d ago", "timestamp": "2026-12-05T10:00:00"},
                    "experience": {"case": 4, "from": 1, "to": 3},
                    "salary": {"salaryValue": "N/A"},
                    "locations": ["Quarry Bay"],
                    "empTypes": [{"name": "Full-time"}],
                    "highlights": ["Python & LLM pipelines"],
                }
            ],
        }
    }
    escaped = json.dumps(json.dumps(payload))
    ct_next_html = f'<script>self.__next_f.push([1,{escaped}])</script>'
    parsed = CTgoodjobsConnector.parse_search_html(ct_next_html, query_track_hint="AI / ML")
    assert len(parsed) == 1
    assert parsed[0].source_job_id == "10357013"
    assert parsed[0].company == "HK FinTech Co"
    assert parsed[0].salary_text == ""
    assert "1-3 years experience" in parsed[0].description

    profile = ProfileConfig()
    profile.search.queries = [
        SearchQueryConfig(query=f"q{i}", track="Data") for i in range(6)
    ]
    li = LinkedInConnector(profile)
    batches = li._batch_queries()
    assert len(batches) == 2
    assert '"q0" OR "q1" OR "q2"' in batches[0][0]


def test_eml_alert_parser_and_browser_capture() -> None:
    msg = EmailMessage()
    msg["From"] = "jobalerts-noreply@linkedin.com"
    msg["Subject"] = "New jobs for data scientist in Hong Kong"
    msg["Date"] = "Mon, 07 Dec 2026 08:30:00 +0800"
    msg.set_content("View jobs online")
    msg.add_alternative(
        """
        <html><body>
          <table>
            <tr><td>
              <a href="https://www.linkedin.com/comm/jobs/view/4099887766/?tracking=xyz">Associate Data Scientist</a>
              <div>HSBC</div>
              <div>Hong Kong (Hybrid)</div>
            </td></tr>
            <tr><td>
              <a href="https://track.example.com/click?url=https%3A%2F%2Fhk.jobsdb.com%2Fjob%2F77665544">LLM Engineer</a>
              <div>Bowtie Life Insurance</div>
              <div>Central, Hong Kong</div>
            </td></tr>
          </table>
        </body></html>
        """,
        subtype="html",
    )
    parsed = parse_eml_bytes(msg.as_bytes())
    assert len(parsed) == 2
    assert {(p.source, p.source_job_id) for p in parsed} == {
        ("linkedin", "4099887766"),
        ("jobsdb", "77665544"),
    }

    payload = BrowserIngestPayload(
        page_url="https://hk.jobsdb.com/data-analyst-jobs",
        jobs=[
            BrowserCapturedJob(
                url="https://hk.jobsdb.com/job/88776655?origin=search",
                title="Decision Analytics Analyst",
                company="Cathay Pacific",
                posted_label="2 hours ago",
            )
        ],
    )
    norm = normalize_browser_payload(payload)
    assert len(norm) == 1
    assert norm[0].source == "jobsdb"
    assert norm[0].source_job_id == "88776655"
    bm = build_bookmarklet_code("http://127.0.0.1:8000")
    assert bm.startswith("javascript:")
    assert "htl;jobs" in bm


def test_google_jobs_quick_links_browser_capture_and_email() -> None:
    profile = ProfileConfig()
    profile.search.queries = [
        SearchQueryConfig(query="data analyst", track="Analyst"),
        SearchQueryConfig(query="business analyst data", track="Analyst"),
        SearchQueryConfig(query="data scientist", track="Data"),
        SearchQueryConfig(query="ai engineer", track="AI / ML"),
        SearchQueryConfig(query="genai llm", track="AI / ML"),
        SearchQueryConfig(query="analytics consultant", track="Consultant"),
    ]

    # Quick launch browser URLs
    quick_links = build_google_jobs_quick_launch_links(profile)
    assert len(quick_links) == 6
    assert "ibp=htl;jobs" in quick_links[0]["url"]
    assert "gl=hk" in quick_links[0]["url"]

    # Google Jobs browser capture normalization
    g_payload = BrowserIngestPayload(
        page_url="https://www.google.com/search?q=data+analyst+hong+kong&ibp=htl;jobs",
        jobs=[
            BrowserCapturedJob(
                url="https://www.google.com/search?q=data+analyst&ibp=htl;jobs#fpstate=tldetail&htivrt=jobs&htidocid=RmU5q8_4OAUvddQhAAAAAA%3D%3D",
                title="Data Analyst",
                company="Mox Bank",
                posted_label="a day ago",
            ),
            BrowserCapturedJob(
                url="https://careers.dbs.com/jobs/999",
                title="AI Specialist",
                company="DBS Bank",
                posted_label="2 hours ago",
            ),
        ],
    )
    g_norm = normalize_browser_payload(g_payload)
    assert len(g_norm) == 2
    assert g_norm[0].source == "google_jobs"
    assert g_norm[0].source_job_id == "RmU5q8_4OAUvddQhAAAAAA=="
    assert g_norm[0].posted_at is not None
    assert g_norm[1].source == "google_jobs"

    # Google Jobs alert email (.eml) parsing with google.com/url redirect unwrapping
    g_msg = EmailMessage()
    g_msg["From"] = "jobs-noreply@google.com"
    g_msg["Subject"] = "New jobs for data analyst in Hong Kong"
    g_msg["Date"] = "Mon, 07 Dec 2026 08:30:00 +0800"
    g_msg.set_content("View jobs")
    g_msg.add_alternative(
        """
        <html><body>
          <div>
            <a href="https://www.google.com/url?q=https%3A%2F%2Fwww.google.com%2Fsearch%3Fq%3Ddata%2Banalyst%26ibp%3Dhtl%3Bjobs%23htidocid%3DAlertJob12345">Junior Decision Analytics Analyst</a>
            <div>HKEX</div>
            <div>Central, Hong Kong</div>
          </div>
        </body></html>
        """,
        subtype="html",
    )
    g_email_jobs = parse_eml_bytes(g_msg.as_bytes())
    assert len(g_email_jobs) == 1
    assert g_email_jobs[0].source == "google_jobs"
    assert g_email_jobs[0].source_job_id == "AlertJob12345"
    assert g_email_jobs[0].company == "HKEX"


def test_connector_should_enrich_and_prioritize_order() -> None:
    profile = load_profile(default_project_root() / "config" / "profile.yaml")
    conn = JobsDBConnector(profile)
    now = datetime.now(UTC)

    p_intern = RawJobPosting(
        source="jobsdb",
        source_job_id="1",
        url="https://hk.jobsdb.com/job/1",
        title="Backend Engineer Intern",
        company="Startup Co",
        posted_at=now - timedelta(hours=2),
    )
    p_intl = RawJobPosting(
        source="jobsdb",
        source_job_id="2",
        url="https://hk.jobsdb.com/job/2",
        title="International Data Analyst",
        company="HK Express",
        posted_at=now - timedelta(days=3),
    )
    p_flex_sen = RawJobPosting(
        source="jobsdb",
        source_job_id="3",
        url="https://hk.jobsdb.com/job/3",
        title="(Senior) Data Analyst",
        company="Bank of China (Hong Kong)",
        posted_at=now - timedelta(days=2),
    )
    p_high_direct = RawJobPosting(
        source="jobsdb",
        source_job_id="4",
        url="https://hk.jobsdb.com/job/4",
        title="AI / LLM Engineer (Python, RAG)",
        company="ZA Bank",
        description="FastAPI, Dify, Docker",
        posted_at=now - timedelta(hours=2),
    )
    p_agency_generic = RawJobPosting(
        source="jobsdb",
        source_job_id="5",
        url="https://hk.jobsdb.com/job/5",
        title="IT Coordinator",
        company="Michael Page",
        posted_at=now - timedelta(days=4),
    )

    assert not conn.should_enrich(p_intern)
    assert conn.should_enrich(p_intl)
    assert conn.should_enrich(p_flex_sen)

    prioritized = conn.prioritize_for_enrichment(
        [p_intern, p_agency_generic, p_intl, p_high_direct]
    )
    assert [p.source_job_id for p in prioritized] == ["4", "2", "5"]


@pytest.mark.asyncio
async def test_ats_watchlist_parses_greenhouse_lever_ashby_and_filters_hk() -> None:
    gh_payload = {
        "jobs": [
            {
                "id": 101,
                "title": "Applied AI Engineer",
                "absolute_url": "https://boards.greenhouse.io/airwallex/jobs/101",
                "location": {"name": "Hong Kong"},
                "updated_at": "2026-12-16T09:00:00Z",
                "departments": [{"name": "AI Platform"}],
                "content": "&lt;p&gt;Build &lt;strong&gt;LLM&lt;/strong&gt; pipelines in Python.&lt;/p&gt;",
            },
            {
                "id": 102,
                "title": "Data Scientist",
                "absolute_url": "https://boards.greenhouse.io/airwallex/jobs/102",
                "location": {"name": "Singapore"},
                "updated_at": "2026-12-16T09:00:00Z",
                "content": "&lt;p&gt;Python &amp; SQL&lt;/p&gt;",
            },
            {
                "id": 103,
                "title": "Office Receptionist",
                "absolute_url": "https://boards.greenhouse.io/airwallex/jobs/103",
                "location": {"name": "Hong Kong"},
                "updated_at": "2026-12-16T09:00:00Z",
                "content": "&lt;p&gt;Front desk duties&lt;/p&gt;",
            },
        ]
    }
    lever_payload = [
        {
            "id": "lev-201",
            "text": "Quantitative Data Analyst",
            "hostedUrl": "https://jobs.lever.co/binance/lev-201",
            "categories": {"location": "Hong Kong", "team": "Risk", "commitment": "Full-time"},
            "workplaceType": "hybrid",
            "createdAt": 1797400000000,
            "descriptionPlain": "SQL and Python risk analytics.",
            "lists": [{"text": "Requirements", "content": "<li>Tableau</li><li>LightGBM</li>"}],
        }
    ]
    ashby_payload = {
        "jobs": [
            {
                "id": "ash-301",
                "title": "Analytics Engineer",
                "jobUrl": "https://jobs.ashbyhq.com/cohere/ash-301",
                "location": "Remote - APAC",
                "secondaryLocations": [{"location": "Hong Kong"}],
                "isRemote": True,
                "publishedAt": "2026-12-16T10:00:00Z",
                "descriptionPlain": "dbt, SQL, Python pipelines.",
            }
        ]
    }

    gh_posts = ATSWatchlistConnector.parse_greenhouse_json(gh_payload, "Airwallex", "airwallex")
    assert len(gh_posts) == 3
    assert "Build LLM pipelines in Python." in gh_posts[0].description

    lev_posts = ATSWatchlistConnector.parse_lever_json(lever_payload, "Binance", "binance")
    assert len(lev_posts) == 1
    assert lev_posts[0].work_mode == "Hybrid"
    assert "Tableau" in lev_posts[0].description

    ash_posts = ATSWatchlistConnector.parse_ashby_json(ashby_payload, "Cohere", "cohere")
    assert len(ash_posts) == 1
    assert "Hong Kong" in ash_posts[0].location

    def handler(request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        if "airwallex" in url:
            return httpx.Response(200, json=gh_payload)
        if "binance" in url:
            return httpx.Response(200, json=lever_payload)
        if "cohere" in url:
            return httpx.Response(200, json=ashby_payload)
        return httpx.Response(404, json={"error": "not found"})

    profile = ProfileConfig()
    profile.search.ats_watchlist = [
        ATSWatchlistEntry(name="Airwallex", platform="greenhouse", slug="airwallex"),
        ATSWatchlistEntry(name="Binance", platform="lever", slug="binance"),
        ATSWatchlistEntry(name="Cohere", platform="ashby", slug="cohere"),
        ATSWatchlistEntry(name="MissingCo", platform="greenhouse", slug="missingco"),
    ]
    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        connector = ATSWatchlistConnector(profile, client=client)
        outcome = await connector.fetch()

    assert outcome.report.status == "partial"
    assert outcome.clean_sweep is False
    assert {p.source_job_id for p in outcome.postings} == {
        "greenhouse:airwallex:101",
        "lever:binance:lev-201",
        "ashby:cohere:ash-301",
    }

    # Workday JSON parsing
    wd_payload = {
        "total": 1,
        "jobPostings": [
            {
                "title": "Data and AI Engineer",
                "externalPath": "/job/Hong-Kong/Data-and-AI-Engineer_12345WD",
                "locationsText": "Hong Kong",
                "postedOn": "Posted 2 Days Ago",
                "timeType": "Full time",
                "bulletFields": ["12345WD"],
            }
        ],
    }
    wd_posts = ATSWatchlistConnector.parse_workday_json(
        wd_payload,
        "PwC",
        "pwc.wd3.myworkdayjobs.com/pwc/Global_Experienced_Careers",
    )
    assert len(wd_posts) == 1
    assert wd_posts[0].source_job_id == "workday:pwc.wd3.myworkdayjobs.com/pwc/Global_Experienced_Careers:12345WD"
    assert wd_posts[0].url == "https://pwc.wd3.myworkdayjobs.com/Global_Experienced_Careers/job/Hong-Kong/Data-and-AI-Engineer_12345WD"


@pytest.mark.asyncio
async def test_big4_connector_deloitte_ey_and_bookmarklet() -> None:
    deloitte_list = {
        "data": {
            "pageForm": {
                "totalPage": 1,
                "pageData": [
                    {
                        "postId": "del123",
                        "postName": "Consultant/ Senior Consultant / Manager (Data Business Analyst) - Hong Kong",
                        "workPlaceStr": "香港",
                        "publishDate": "2026-12-17 10:00:00",
                        "postTypeName": "Consulting",
                    },
                    {
                        "postId": "del999",
                        "postName": "Data Engineer",
                        "workPlaceStr": "上海",
                        "publishDate": "2026-12-17 10:00:00",
                    },
                ],
            }
        }
    }
    deloitte_detail = {
        "data": {
            "workContent": "<p>Build <strong>Python</strong> and SQL analytics pipelines.</p>"
        }
    }
    ey_search_html = """
    <table>
      <tr class="data-row">
        <td><a class="jobTitle-link" href="/ey/job/Hong-Kong-FSO-Risk-Consulting-Data-Analytics/698759901/">FSO - Risk Consulting - Data Analytics - Hong Kong</a></td>
        <td><span class="jobLocation">Hong Kong, Hong Kong, CN</span></td>
        <td><span class="jobDate"></span></td>
      </tr>
      <tr class="data-row">
        <td><a class="jobTitle-link" href="/ey/job/Macau-Audit-Staff/698759999/">Assurance - Audit - Staff - Macau</a></td>
        <td><span class="jobLocation">Macau, Macau, MO</span></td>
        <td><span class="jobDate"></span></td>
      </tr>
    </table>
    """
    ey_detail_html = """
    <html>
      <head><meta itemprop="datePosted" content="Tue Dec 08 02:00:00 UTC 2026" /></head>
      <body><span class="jobdescription"><p>Python, SQL, GenAI, RAG risk consulting.</p></span></body>
    </html>
    """

    def handler(request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        if "listPositionDetail" in url:
            return httpx.Response(200, json=deloitte_detail)
        if "listPosition" in url:
            return httpx.Response(200, json=deloitte_list)
        if "/ey/search/" in url:
            return httpx.Response(200, text=ey_search_html)
        if "/ey/job/" in url:
            return httpx.Response(200, text=ey_detail_html)
        return httpx.Response(404)

    profile = load_profile(default_project_root() / "config" / "profile.yaml")
    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        conn = Big4Connector(profile, client=client)
        outcome = await conn.fetch()
        assert outcome.report.status == "ok"
        assert outcome.clean_sweep is True
        assert {p.source_job_id for p in outcome.postings} == {"deloitte:del123", "ey:698759901"}
        del_post = next(p for p in outcome.postings if p.source_job_id == "deloitte:del123")
        assert "Python and SQL analytics pipelines" in del_post.description
        ey_post = next(p for p in outcome.postings if p.source_job_id == "ey:698759901")
        assert ey_post.posted_at is not None and ey_post.posted_at.day == 8

        single = await conn.enrich_single(del_post.url, "deloitte:del123")
        assert single["status"] == "ok"

    # Big 4 bookmarklet normalization & quick launch
    links = build_big4_quick_launch_links()
    assert len(links) == 4
    b_payload = BrowserIngestPayload(
        page_url="https://app.mokahr.com/social-recruitment/kpmg/74216#/jobs",
        jobs=[
            BrowserCapturedJob(
                url="https://app.mokahr.com/social-recruitment/kpmg/74216#/jobs/98765",
                title="Data & AI Consultant",
                company="",
                posted_label="1 day ago",
            ),
            BrowserCapturedJob(
                url="https://ehjobs.deloitte.com.cn/SU649e304a6a9f0ef690533e9a/pb/posDetail.html?postId=del123&postType=2",
                title="Analytics Consultant",
                company="",
            ),
        ],
    )
    b_norm = normalize_browser_payload(b_payload)
    assert b_norm[0].source == "big4"
    assert b_norm[0].company == "KPMG"
    assert b_norm[0].source_job_id == "kpmg:98765"
    assert b_norm[1].source == "big4"
    assert b_norm[1].company == "Deloitte"
    assert b_norm[1].source_job_id == "deloitte:del123"


def test_gt_mt_connector_targets_and_relevance() -> None:
    profile = load_profile(default_project_root() / "config" / "profile.yaml")
    ct = CTgoodjobsConnector(profile)
    targets = [url for url, _ in ct.build_category_targets()]
    assert any("management-trainee-jobs" in u for u in targets)
    assert any("graduate-trainee-jobs" in u for u in targets)

    assert ATSWatchlistConnector._matches_role_relevance(
        "Graduate Trainee - Technology",
        "",
        profile,
    )
