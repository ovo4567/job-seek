"""Tests for JobsDB, CTgoodjobs, LinkedIn, Email Alert, and Browser Capture parsers."""

from __future__ import annotations

import json
from email.message import EmailMessage

from jobseek.config import ProfileConfig, SearchQueryConfig
from jobseek.connectors.base import looks_like_anti_bot_or_gate
from jobseek.connectors.browser_ingest import (
    BrowserCapturedJob,
    BrowserIngestPayload,
    build_bookmarklet_code,
    normalize_browser_payload,
)
from jobseek.connectors.ctgoodjobs import CTgoodjobsConnector
from jobseek.connectors.email_parser import parse_eml_bytes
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
    assert build_bookmarklet_code("http://127.0.0.1:8000").startswith("javascript:")
