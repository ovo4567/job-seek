# JobSeek — Daily HK Job Diff & Triage Platform

A local-first job discovery and daily diff dashboard tailored for **Hong Kong** roles across **Data**, **AI / ML**, **Consultant**, and **Analyst** tracks on **JobsDB**, **LinkedIn**, and **CTgoodjobs**.

## Core Features

- **True Daily Diff Engine**: Tracks historical snapshots in SQLite (`data/jobseek.db`) and classifies every listing into `NEW`, `UPDATED` (with line-by-line JD diff), `REPOST` (same company/role refreshed with a new ID), `SEEN`, and `CLOSED`.
- **Cross-Platform Deduplication**: Merges identical openings posted across JobsDB, LinkedIn, and CTgoodjobs into a single canonical card with all source links.
- **HK Noise & Freshness Filtering**: Automatically filters out listings older than your freshness window (default `7` days), senior/manager roles (`> 3.5` yrs experience or senior titles), and false-positive titles (`Property Consultant`, `Beauty Consultant`, `Sales Consultant`, `Lab/QC Analyst`, `CPA/Audit`, `Data Entry`, etc.).
- **Explainable CV Fit Scoring**: Matches each listing against your skills (`Python`, `SQL`, `LLM`, `RAG`, `Dify`, `FastAPI`, `Docker`, `LightGBM`, `PyTorch`, `Tableau`, `BigQuery`, `UiPath`, etc.) and highlights matched vs stretch skills.
- **Zero-Anti-Bot-Friction Importers**:
  - Polite live fetchers for JobsDB, CTgoodjobs, and LinkedIn guest endpoints (respects rate limits/bot walls without bypassing).
  - **1-Click Browser Bookmarklet** (+ clipboard fallback) to capture visible cards directly from your logged-in Chrome/Safari tab.
  - **Job Alert Email Parser** (`.eml` upload, raw paste, or IMAP sync) for JobsDB, LinkedIn, and CTgoodjobs daily email alerts.

## Quick Start

```bash
# 1. Start the web dashboard
.venv/bin/jobseek serve
```

Open `http://127.0.0.1:8000` in your browser.

You can either:
1. Click **Fetch Latest** to sweep JobsDB, LinkedIn, and CTgoodjobs.
2. Click **Import / Bookmarklet** to drag the 1-click bookmarklet to your browser bar or upload `.eml` alert emails.
3. Click **Demo Diff** (or run `.venv/bin/jobseek seed-demo`) to inspect a sample 2-day diff snapshot (`NEW`, `UPDATED` inline diff, `REPOST`, merged cross-platform listing, and filtered noise/old jobs).

## CLI Commands

```bash
.venv/bin/jobseek serve                          # Start web UI on http://127.0.0.1:8000
.venv/bin/jobseek fetch --notify                 # Fetch live listings and show macOS/Telegram notification
.venv/bin/jobseek import-email alert.eml         # Parse a saved job alert email
.venv/bin/jobseek digest                         # Print prioritized daily diff summary
.venv/bin/jobseek schedule-install --hour 8 --minute 30   # Schedule daily auto-fetch on macOS (launchd)
.venv/bin/jobseek schedule-uninstall             # Remove daily macOS schedule
```

## Optional Configuration (`.env`)

Copy `.env.example` to `.env` to enable:
- **AI Fit Summary**: Set `JOBSEEK_LLM_API_KEY` (works with OpenAI, OpenRouter, or any OpenAI-compatible endpoint).
- **IMAP Alert Sync**: Set `JOBSEEK_IMAP_HOST`, `JOBSEEK_IMAP_USERNAME`, and `JOBSEEK_IMAP_PASSWORD`.
- **Telegram Daily Digest**: Set `JOBSEEK_TELEGRAM_BOT_TOKEN` and `JOBSEEK_TELEGRAM_CHAT_ID`.
