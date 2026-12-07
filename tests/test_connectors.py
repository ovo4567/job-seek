"""Tests for JobsDB, CTgoodjobs, LinkedIn, Email Alert, and Browser Capture parsers."""

from __future__ import annotations

import asyncio
import json
from email.message import EmailMessage

import httpx

from jobseek.config import AppSettings, ProfileConfig, SearchQueryConfig
from jobseek.connectors.base import looks_like_anti_bot_or_gate
from jobseek.connectors.browser_ingest import (
    BrowserCapturedJob,
    BrowserIngestPayload,
    build_bookmarklet_code,
    normalize_browser_payload,
)
from jobseek.connectors.ctgoodjobs import CTgoodjobsConnector
from jobseek.connectors.email_parser import parse_eml_bytes
from jobseek.connectors.google_jobs import GoogleJobsConnector
from jobseek.connectors.jobsdb import JobsDBConnector
from jobseek.connectors.linkedin import LinkedInConnector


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


def test_google_jobs_connector_api_html_email_and_bookmarklet() -> None:
    profile = ProfileConfig()
    profile.search.queries = [
        SearchQueryConfig(query="data analyst", track="Analyst"),
        SearchQueryConfig(query="business analyst data", track="Analyst"),
        SearchQueryConfig(query="data scientist", track="Data"),
        SearchQueryConfig(query="ai engineer", track="AI / ML"),
        SearchQueryConfig(query="genai llm", track="AI / ML"),
        SearchQueryConfig(query="analytics consultant", track="Consultant"),
    ]

    # Unconfigured without API key returns clean unconfigured status without network call
    unconfigured = GoogleJobsConnector(
        profile,
        settings=AppSettings(serpapi_api_key="", searchapi_api_key=""),
    )
    unconf_outcome = asyncio.run(unconfigured.fetch())
    assert unconf_outcome.postings == []
    assert unconf_outcome.report.status == "unconfigured"
    assert unconf_outcome.clean_sweep is False

    # Track grouping keeps API calls <= 4
    grouped = unconfigured._select_queries()
    assert len(grouped) == 4

    # Quick launch browser URLs
    quick_links = GoogleJobsConnector.build_quick_launch_links(profile)
    assert len(quick_links) == 6
    assert "ibp=htl;jobs" in quick_links[0]["url"]
    assert "gl=hk" in quick_links[0]["url"]

    # SerpAPI / SearchAPI payload parsing (prefers direct company portal link)
    sample_api_payload = {
        "jobs_results": [
            {
                "job_id": "RmU5q8_4OAUvddQhAAAAAA==",
                "title": "Associate AI Engineer",
                "company_name": "HSBC Hong Kong",
                "location": "Hong Kong",
                "via": "via LinkedIn",
                "description": "Build RAG and FastAPI pipelines in Python.",
                "detected_extensions": {
                    "posted_at": "18 hours ago",
                    "schedule_type": "Full-time",
                    "salary": "HK$35,000 a month",
                    "work_from_home": True,
                },
                "apply_options": [
                    {"title": "LinkedIn", "link": "https://www.linkedin.com/jobs/view/4123456789"},
                    {"title": "HSBC Careers", "link": "https://mycareer.hsbc.com/en_GB/external/PipelineDetail/12345"},
                ],
            },
            {
                "job_id": "x" * 120,
                "title": "Junior Data Scientist",
                "company_name": "Cathay Pacific",
                "location": "Hong Kong",
                "job_highlights": [
                    {"title": "Qualifications", "items": ["Python and SQL", "1-3 years experience"]}
                ],
                "extensions": ["2 days ago", "Full-time", "Hybrid"],
                "share_link": "https://www.google.com/search?q=cathay&ibp=htl;jobs#htidocid=abc",
            },
        ]
    }
    parsed = GoogleJobsConnector.parse_api_response(sample_api_payload, query_track_hint="AI / ML")
    assert len(parsed) == 2
    assert parsed[0].source == "google_jobs"
    assert parsed[0].source_job_id == "RmU5q8_4OAUvddQhAAAAAA=="
    assert parsed[0].url == "https://mycareer.hsbc.com/en_GB/external/PipelineDetail/12345"
    assert parsed[0].work_mode == "Remote"
    assert parsed[0].salary_text == "HK$35,000 a month"
    assert parsed[0].employment_type == "Full-time"
    assert parsed[1].source_job_id.startswith("gj_")
    assert parsed[1].work_mode == "Hybrid"
    assert "Python and SQL" in parsed[1].description

    # Mocked async live fetch via SerpAPI transport
    async def _run_mock_fetch() -> object:
        def handler(request: httpx.Request) -> httpx.Response:
            assert request.url.host == "serpapi.com"
            assert request.url.params["engine"] == "google_jobs"
            assert request.url.params["gl"] == "hk"
            return httpx.Response(200, json=sample_api_payload)

        transport = httpx.MockTransport(handler)
        async with httpx.AsyncClient(transport=transport) as client:
            conn = GoogleJobsConnector(
                profile,
                client=client,
                settings=AppSettings(serpapi_api_key="test-key-secret"),
            )
            return await conn.fetch()

    outcome = asyncio.run(_run_mock_fetch())
    assert outcome.report.status == "ok"
    assert outcome.clean_sweep is True
    assert len(outcome.postings) == 2

    # JSON-LD HTML fallback
    ld_html = """
    <html><script type="application/ld+json">
    {"@type": "JobPosting", "title": "Analytics Consultant", "hiringOrganization": {"name": "PwC HK"},
     "url": "https://pwc.example.com/jobs/1", "datePosted": "2026-12-06", "description": "<p>SQL & Tableau</p>"}
    </script></html>
    """
    ld_parsed = GoogleJobsConnector.parse_search_html(ld_html, query_track_hint="Consultant")
    assert len(ld_parsed) == 1
    assert ld_parsed[0].source == "google_jobs"
    assert ld_parsed[0].company == "PwC HK"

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
