# JobSeek — Daily HK Job Diff & Shortlist Workflow

Local-first Hong Kong job discovery, daily diffing, warm-path outreach, and Chrome-assisted applying across **Data**, **AI / ML**, **Consultant**, **Analyst**, and **Graduate / MT** tracks — with **zero external LLM or search API keys**.

## 1. What It Searches

Configured in [`config/profile.yaml`](config/profile.yaml) (`location: Hong Kong`, `max_age_days: 7`):

- **Search Keywords by Track** (used on JobsDB, LinkedIn, and Google Jobs quick-links; mapped to IT/Data/Consulting/Quant categories plus `/jobs/management-trainee-jobs` and `/jobs/graduate-trainee-jobs` on CTgoodjobs):
  - **AI / ML**: `ai engineer`, `machine learning engineer`, `genai llm`
  - **Data**: `data scientist`
  - **Analyst**: `data analyst`, `business analyst data`
  - **Consultant**: `analytics consultant`
  - **Graduate / MT**: `graduate trainee`, `management trainee`, `graduate program technology data`, `fresh graduate data ai`
- **Live Sources**:
  - **JobsDB**, **LinkedIn** (guest endpoints), and **CTgoodjobs**
  - **Direct ATS Watchlist (`ats_watchlist`)**: public **Greenhouse** (`airwallex`, `stripe`, `databricks`, `cloudflare`, `janestreet`, `point72`, `imc`, `circle`, `okx`), **Lever** (`binance`), **Ashby**, and **Workday** feeds, pre-filtered to Hong Kong / unrestricted remote and Data, AI, Analytics, Consulting, or Graduate / Trainee titles
  - **Big 4 Official (`big4`)**: live direct fetch from **Deloitte HK** (`ehjobs.deloitte.com.cn`) and **EY HK** (`careers.ey.com`) filtered to Data, AI, Analytics, Consulting, Risk, Digital, or Graduate/Trainee/Associate titles, plus 1-click **Import / Bookmarklet** quick-launch links for **KPMG HK** (MokaHR) and **PwC HK**
  - **Backup / Zero-Block Importers**: 1-click **Browser Bookmarklet** (including Google Jobs HK) and **Email Alert Parser** (`.eml`, raw paste, or optional IMAP sync)

## 2. Filtering & Scoring Logic

Implemented in [`config/profile.yaml`](config/profile.yaml), [`src/jobseek/matcher.py`](src/jobseek/matcher.py), and [`src/jobseek/diff_engine.py`](src/jobseek/diff_engine.py):

- **Daily Diff & Aging**: Deduplicates cross-platform listings into one card and classifies each as `NEW`, `UPDATED` (with line diff), `REPOST` (same company/role with a new ID), `SEEN`, or `CLOSED`. Prior-HK-day `NEW` roles auto-age into `SEEN` so **New Today** shows only today; `Shortlist` and `Applied` roles are protected from auto-closing.
- **Freshness & Location**: Filters posts older than `7` days (`is_stale`) and non-HK non-remote cities (e.g. Singapore, Tokyo, London, Shenzhen); strips inline HTML highlight tags (e.g. `<strong>`) and glued `"New"` scraper suffixes from titles.
- **Seniority (`max_yoe_allowed: 3.5`)**: Auto-infers `0–1` yr YOE for fresh-grad / GT / MT titles (`graduate trainee`, `management trainee`, `graduate program/scheme`, `campus hire`, `entry-level`) when no numeric YOE is stated. Filters `> 3.5` yrs experience or senior titles (`senior`, `sr.`, `lead`, `manager`, `director`, `vp`, `head of`, `principal`, `chief`, `avp`, `svp`, `partner`, `staff engineer`), **except** HK flexible formats kept when YOE fits:
  - `(Senior) ...` optional seniority titles
  - Dual-level & multi-band titles (`Analyst / Senior Analyst`, `Consultant / Senior Consultant / Manager`, `Senior / Engineer`)
  - `Assistant ... Manager` (without hard-senior keywords)
  - `Senior` titles explicitly requiring `<= 2.0` yrs experience
- **Noise Exclusions**: Filters `intern` / `internship` / `summer intern`, irrelevant HK roles (`property/beauty/sales consultant`, `wealth management`, `cpa/accounting/audit`, `lab/qc analyst`, `data entry/clerk/retail/customer service`, non-target GT/MT streams like civil/QS/MEP engineering, hotel/F&B, merchandising, property management), and muted companies.
- **Agency Tagging**: Tags HK recruitment agencies (`Michael Page`, `Hays`, `Morgan McKinley`, `CL Technical Services`, `Ambition`, etc., or `"our client"` JD cues) as `AGENCY` while keeping consulting employers (`Accenture`, `Deloitte`, `KPMG`, `PwC`, `EY`) direct; toggle via **Direct Only / Agency Only**.
- **Fit Score (0–100) & Enrichment**: Scores CV skill matches (high skills up to `50` incl. title bonus, medium up to `22`, domain up to `10` with language points capped at `2`), target track (`+10`), YOE fit (`<= 3.0` yrs `+8`), and freshness (`<48h` `+5`). Detail fetching prioritizes promising direct roles first (`30` per run on JobsDB, CTgoodjobs, and Big 4; `10` on LinkedIn), with **Fetch Full JD** / **Enrich Snippets** for remaining `SNIPPET` cards.

## 3. How to Use It

### Daily Dashboard Loop
1. Start the UI and open `http://127.0.0.1:8000`:
   ```bash
   .venv/bin/jobseek serve
   ```
2. Click **Fetch Latest** (and **Enrich Snippets** to backfill remaining short cards), or open **Import / Bookmarklet** for 1-click **KPMG HK**, **PwC HK**, and **Google Jobs HK** capture or `.eml`/clipboard import.
3. Filter by track pills (including **Graduate / MT**), **Direct Only**, or source (**Big 4 Official**, **Direct ATS**, etc.), inspect **Closed** as needed, and triage via keyboard: `j`/`k` navigate, `s` shortlist, `a` mark applied, `x` hide, `/` search.
4. For shortlisted roles, use **Conversion & Warm Path**: click **Build Track CVs** to compile 4 track-tailored 2-page PDFs (`ai_ml`, `data`, `analyst`, `consultant`) into `config/cv/variants/` (`Graduate / MT` recommends a matched technical track or defaults to `consultant`), open 1-click HKU / Ex-DBS / Ex-QBE / Ex-HK Express LinkedIn searches, copy an outreach draft, and apply in Chrome via [`.agents/skills/apply-shortlist/SKILL.md`](.agents/skills/apply-shortlist/SKILL.md) (human review before submitting).

### CLI Commands

```bash
.venv/bin/jobseek serve                                                    # Start web dashboard (127.0.0.1:8000)
.venv/bin/jobseek fetch [--sources jobsdb,linkedin,ctgoodjobs,ats_watchlist,big4] [--notify]
.venv/bin/jobseek enrich [--limit 20]                                      # Backfill full JDs for top snippet-only roles
.venv/bin/jobseek reevaluate                                               # Re-run title cleanup, YOE, filters & scoring
.venv/bin/jobseek build-cvs                                                # Compile track CV PDFs from config/cv/*.tex
.venv/bin/jobseek shortlist [--json]                                       # List saved roles + recommended_cv
.venv/bin/jobseek job-info <job_id> [--json]                               # Inspect JD, recommended_cv & warm_paths
.venv/bin/jobseek mark-applied <job_id> [--cv-variant <slug>] --notes ".." # Mark applied & record CV variant
.venv/bin/jobseek import-email alert.eml                                   # Parse a saved alert email
.venv/bin/jobseek digest                                                   # Print daily diff summary
.venv/bin/jobseek schedule-install --hour 8 --minute 30                    # Optional daily macOS launchd fetch
```

### Customize
- **Queries, Filters, Watchlist, CV Variants**: edit [`config/profile.yaml`](config/profile.yaml) (or **Settings** in the UI).
- **Application Facts & Master CV**: run `.venv/bin/jobseek init-candidate` to manage `config/candidate.md`, and keep your `.tex` / `.pdf` CV under `config/cv/`.
- **Optional IMAP Alert Sync**: copy `.env.example` to `.env` and set `JOBSEEK_IMAP_HOST`, `JOBSEEK_IMAP_USERNAME`, and `JOBSEEK_IMAP_PASSWORD`.
