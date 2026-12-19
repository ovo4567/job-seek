---
name: apply-shortlist
description: >-
  Use when the user asks to apply to shortlisted jobs in JobSeek, fill a job
  application from candidate.md in external Google Chrome, or work through saved
  JobSeek roles with human-in-the-loop review before submission.
---

# Apply to Shortlisted Jobs (External Chrome + Human-in-the-Loop)

Use this skill to fill job applications in the user's real external **Google Chrome** browser (via the Chrome DevTools MCP plugin) using `config/candidate.md` and JobSeek's SQLite database — **with zero external LLM API keys** and **strict human-in-the-loop review before final submission**.

## Strict Guardrails

1. **NEVER auto-submit**: Never click any final submission button (`Submit`, `Submit application`, `Send application`, `Complete application`, `Confirm & Apply`, `提交申請`, `遞交申請`, `確認申請`). Always stop on the final review/submit step.
2. **NEVER bypass login, 2FA, or CAPTCHA**: If a portal shows a sign-in wall, Google OAuth prompt, 2FA check, or CAPTCHA / human verification challenge, **pause immediately** and ask the user to complete it manually in Chrome before continuing.
3. **Never fabricate facts**: Ground every form answer strictly in `config/candidate.md` and the target job description. If required personal facts (e.g., HKID, references, blank salary expectations) or legal/marketing consent checkboxes are unknown or missing, leave them blank and list them clearly for the user to complete.

---

## Workflow

### Step 1: Load Candidate Context
1. Read `config/candidate.md`.
2. Check for any remaining `TODO_` placeholders (such as `email`, `phone_number`, `linkedin_url`, `resume_pdf_path`, or `expected_salary_hkd_monthly`) or a missing resume file on disk. Warn the user upfront about any missing items so they know which fields will be left for manual input.
3. Verify that `resume_pdf_path` points inside the workspace under `config/cv/` (e.g. `config/cv/Alex_Wong_CV.pdf`, alongside `config/cv/Alex_Wong_CV.tex` if present). Chrome DevTools MCP's `upload_file` rejects paths outside the configured workspace root, so keep CV files inside `config/cv/` (gitignored) rather than external folders like `~/Desktop/`. If track-tailored PDFs exist under `config/cv/variants/`, prefer the role's `recommended_cv.active_pdf_path` returned by `jobseek shortlist --json` or `jobseek job-info <job_id> --json`. If `candidate.md` lacks exact dates, project details, or certifications needed by a form, read the CV under `config/cv/` rather than guessing.

### Step 2: Load Shortlisted Jobs (or Specific Job)
- If the user wants to work from their JobSeek shortlist, run:
  ```bash
  .venv/bin/jobseek shortlist --json
  ```
- If the user named a specific job ID, run:
  ```bash
  .venv/bin/jobseek job-info <job_id> --json
  ```
- If the user provided a raw URL not in JobSeek, use that URL directly and read the job description from the page in Chrome.
- If multiple jobs are shortlisted, display the numbered list (`id`, `fit_score`, `title`, `company`, `sources`) and confirm starting with the top role (or whichever job the user selects). Process **one job at a time**.

### Step 3: Open & Navigate the Application in External Chrome
Use the **Chrome DevTools** MCP tools (always pass `pageId` to page-scoped tools):
1. Check existing tabs with `list_pages`, or open the chosen job URL with `new_page` / `navigate_page`.
2. Wait for load (`wait_for`) and inspect the page with `take_snapshot`.
3. If a **login / 2FA / CAPTCHA** gate appears:
   - Stop immediately, tell the user what gate is blocking the tab, and wait for them to sign in or verify manually in Chrome.
   - Once they confirm, call `take_snapshot` again to resume.
4. Click the portal's entry Apply trigger (`Quick apply`, `Easy Apply`, `Apply Now`, `Apply Manually`, etc.) when still on a job description landing page:
   - Check `list_pages` afterward — external ATS links (Greenhouse, Lever, Workday, Ashby, SmartRecruiters, bank portals) often open in a **new tab**; switch `pageId` to the newly opened tab.

### Step 4: Fill Fields Step-by-Step (Stopping Before Submit)
For each step of the application form:
1. Call `take_snapshot` to get exact element `uid`s and labels.
2. Fill standard fields deterministically from `config/candidate.md` (`fill` for inputs/textareas, `click` for radios/select options/comboboxes, `upload_file` with `recommended_cv.active_pdf_path` when available or `resume_pdf_path` under `config/cv/` for resume PDF inputs; preserve already-filled portal profile values unless clearly wrong).
   - If a custom dropdown or file upload widget cannot be interacted with reliably, skip it and record it under **Needs Manual Review** instead of guessing.
3. For custom screening questions, open-ended prompts, and cover notes:
   - Draft concise, metric-driven answers tailored to the job description using only verified experience and projects from `config/candidate.md`.
   - Enter the drafted text with `fill`.
4. If the portal has a safe intermediate step button (`Next`, `Continue`, `Save and continue`, `Review`) — and **NOT** a final Submit button — click it, wait briefly, take a fresh `take_snapshot`, and repeat until reaching the final review/submit step.

### Step 5: Human-in-the-Loop Handoff
Once you reach the final review/submit step (or hit a required field that needs human input):
1. Stop and present a concise **Review Summary** in chat:
   - **Role & URL**: Title, Company, active tab URL
   - **Filled from `candidate.md`**: Key profile fields & resume upload status
   - **Drafted Screening Answers / Cover Note**: Exact questions and drafted answers so the user can review/edit wording
   - **Needs Your Attention**: Any missing fields, consent checkboxes, or widgets requiring manual selection in Chrome
2. Ask the user to review the Chrome tab, adjust anything they want, click **Submit** themselves, and reply when done (or ask you to revise a specific answer).

### Step 6: Record Submission in JobSeek
Only **after** the user explicitly confirms they submitted the application:
1. Run:
   ```bash
   .venv/bin/jobseek mark-applied <job_id> --cv-variant "<slug>" --notes "<concise summary of cover note & Q&A>"
   ```
   *(Omit `--cv-variant` if using the default master CV, and skip this step if the user applied from a raw URL that has no `job_id` in JobSeek.)*
2. Confirm the job is marked `applied` and ask if the user wants to move on to the next shortlisted job.
