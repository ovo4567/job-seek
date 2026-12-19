const state = {
  tab: "new",
  track: "all",
  source: "all",
  employerType: "all",
  maxAgeDays: "",
  maxYoe: "",
  minScore: "0",
  sort: "fit_score",
  search: "",
  jobs: [],
  selectedJobId: null,
  selectedDetail: null,
  stats: null,
  bookmarklet: "",
  health: {},
};

const $ = (sel) => document.querySelector(sel);
const $$ = (sel) => Array.from(document.querySelectorAll(sel));

const SOURCE_LABELS = {
  jobsdb: "JobsDB",
  linkedin: "LinkedIn",
  ctgoodjobs: "CTgoodjobs",
  google_jobs: "Google Jobs",
  ats_watchlist: "Direct ATS",
  big4: "Big 4 Official",
  email: "Email",
  manual: "Manual",
};

function formatSourceName(src) {
  const key = String(src || "").toLowerCase();
  return SOURCE_LABELS[key] || src || "Unknown";
}

function esc(str) {
  const div = document.createElement("div");
  div.textContent = str == null ? "" : String(str);
  return div.innerHTML;
}

function formatRelTime(isoStr) {
  if (!isoStr) return "Unknown date";
  const dt = new Date(isoStr);
  if (Number.isNaN(dt.getTime())) return isoStr;
  const diffSec = Math.max(0, Math.floor((Date.now() - dt.getTime()) / 1000));
  if (diffSec < 3600) return `${Math.max(1, Math.floor(diffSec / 60))}m ago`;
  if (diffSec < 86400) return `${Math.floor(diffSec / 3600)}h ago`;
  return `${Math.floor(diffSec / 86400)}d ago`;
}

function toast(msg, kind = "info") {
  const el = document.createElement("div");
  el.className = `toast ${kind}`;
  el.textContent = msg;
  $("#toast-container").appendChild(el);
  setTimeout(() => el.remove(), 4800);
}

async function api(url, opts = {}) {
  const resp = await fetch(url, opts);
  const text = await resp.text();
  let data = null;
  try {
    data = text ? JSON.parse(text) : null;
  } catch {
    data = text;
  }
  if (!resp.ok) {
    const detail = data && data.detail ? data.detail : `HTTP ${resp.status}`;
    throw new Error(detail);
  }
  return data;
}

async function refreshAll() {
  await Promise.all([loadStats(), loadJobs()]);
}

async function loadHealth() {
  state.health = await api("/api/health");
  const imapBox = $("#imap-status-box");
  if (imapBox) {
    imapBox.textContent = state.health.imap_configured
      ? "IMAP credentials detected in .env — ready to sync."
      : "IMAP not configured yet. Add JOBSEEK_IMAP_HOST / USERNAME / PASSWORD in .env.";
  }
}

async function loadStats() {
  const stats = await api("/api/stats");
  state.stats = stats;
  $("#count-new").textContent = stats.new_today;
  $("#count-updated").textContent = stats.updated;
  $("#count-reposts").textContent = stats.reposts;
  $("#count-saved").textContent = stats.saved;
  $("#count-applied").textContent = stats.applied;
  $("#count-all").textContent = stats.all_active;
  $("#count-filtered").textContent = stats.filtered;
  if ($("#count-closed")) $("#count-closed").textContent = stats.closed || 0;

  const demoBtn = $("#btn-demo-action");
  if (stats.has_demo_data) {
    demoBtn.textContent = "Clear Demo";
    demoBtn.classList.add("btn-danger");
  } else {
    demoBtn.textContent = "Demo Diff";
    demoBtn.classList.remove("btn-danger");
  }

  const sub = $("#last-run-status");
  if (stats.last_run) {
    const lr = stats.last_run;
    const sum = lr.summary || {};
    const when = formatRelTime(lr.completed_at || lr.started_at);
    const demoTag = lr.is_demo ? " · DEMO" : "";
    sub.textContent = `Last ${lr.trigger_type} sync ${when}: +${sum.new || 0} new, ${sum.updated || 0} updated, ${sum.repost || 0} reposts${demoTag}`;
  } else {
    sub.textContent = "No sync runs yet — click Fetch Latest, Import, or Demo Diff";
  }
}

async function loadJobs() {
  const params = new URLSearchParams({
    tab: state.tab,
    sort: state.sort,
  });
  if (state.track !== "all") params.set("track", state.track);
  if (state.source !== "all") params.set("source", state.source);
  if (state.employerType !== "all") params.set("employer_type", state.employerType);
  if (state.maxAgeDays) params.set("max_age_days", state.maxAgeDays);
  if (state.maxYoe) params.set("max_yoe", state.maxYoe);
  if (Number(state.minScore) > 0) params.set("min_score", state.minScore);
  if (state.search.trim()) params.set("search", state.search.trim());

  const jobs = await api(`/api/jobs?${params.toString()}`);
  state.jobs = jobs;
  renderJobList();

  if (jobs.length === 0) {
    state.selectedJobId = null;
    state.selectedDetail = null;
    renderEmptyDetail();
    return;
  }

  const stillPresent = jobs.find((j) => j.id === state.selectedJobId);
  await selectJob(stillPresent ? stillPresent.id : jobs[0].id);
}

function renderJobList() {
  const container = $("#job-list");
  if (!state.jobs.length) {
    container.innerHTML = `<div style="padding:28px;text-align:center;color:var(--text-muted)">No jobs in this view matching your current filters.</div>`;
    return;
  }

  container.innerHTML = state.jobs
    .map((job) => {
      const scoreClass = job.fit_score >= 78 ? "score-high" : job.fit_score >= 55 ? "score-mid" : "score-low";
      const sourceBadges = Array.from(new Set(job.sources.map((s) => s.source)))
        .map((s) => `<span class="badge badge-source">${esc(formatSourceName(s))}</span>`)
        .join("");
      const demoBadge = job.is_demo ? `<span class="badge badge-DEMO">DEMO</span>` : "";
      const agencyBadge = job.is_agency
        ? `<span class="badge badge-AGENCY" title="${esc(job.agency_reason || "Recruitment / staffing agency")}">AGENCY</span>`
        : "";
      const snippetBadge =
        !job.is_demo && (job.description_text || "").length < 250
          ? `<span class="badge badge-SNIPPET" title="Short snippet only — click Fetch Full JD to enrich">SNIPPET</span>`
          : "";
      const yoeText =
        job.min_yoe != null
          ? job.max_yoe != null
            ? `${job.min_yoe}-${job.max_yoe}y`
            : `${job.min_yoe}+y`
          : "YOE n/a";
      const postedText = job.posted_at ? formatRelTime(job.posted_at) : `Seen ${formatRelTime(job.first_seen_at)}`;
      const selected = job.id === state.selectedJobId ? "selected" : "";
      const repostNote =
        job.diff_status === "REPOST" && job.previous_seen_at
          ? `<span>Repost (prev ${formatRelTime(job.previous_seen_at)})</span>`
          : "";
      const noiseBanner = job.noise_reason
        ? `<div class="noise-banner">${esc(job.noise_reason)}</div>`
        : "";

      return `
        <article class="job-card ${selected}" data-id="${job.id}">
          <div class="card-top">
            <div class="badges-row">
              <span class="badge badge-${esc(job.diff_status)}">${esc(job.diff_status)}</span>
              ${demoBadge}
              ${agencyBadge}
              ${snippetBadge}
              ${sourceBadges}
            </div>
            <span class="score-pill ${scoreClass}">${job.fit_score}%</span>
          </div>
          <div class="card-title">${esc(job.title)}</div>
          <div class="card-company">${esc(job.company)} · ${esc(job.location)}</div>
          <div class="card-meta">
            <span>${esc(job.primary_track)}</span>
            <span>${esc(yoeText)}</span>
            <span>${esc(postedText)}</span>
            ${job.salary_text ? `<span>${esc(job.salary_text)}</span>` : ""}
            ${repostNote}
          </div>
          ${noiseBanner}
        </article>
      `;
    })
    .join("");

  $$(".job-card").forEach((el) => {
    el.addEventListener("click", () => selectJob(Number(el.dataset.id)));
  });
}

function renderEmptyDetail() {
  $("#job-detail-pane").innerHTML = `
    <div class="empty-detail">
      <h2>No listings in "${esc(state.tab)}"</h2>
      <p>Try switching diff tabs, loosening filters, fetching live listings, or loading the 2-day Demo Diff.</p>
    </div>
  `;
}

async function selectJob(jobId) {
  state.selectedJobId = jobId;
  $$(".job-card").forEach((el) => {
    el.classList.toggle("selected", Number(el.dataset.id) === jobId);
  });

  try {
    const detail = await api(`/api/jobs/${jobId}`);
    state.selectedDetail = detail;
    renderJobDetail(detail);
  } catch (err) {
    toast(`Failed to load job details: ${err.message}`, "error");
  }
}

function renderJobDetail(detail) {
  const { job, snapshots, diff_chunks, recommended_cv: recCv = {}, warm_paths: warmPaths = {} } = detail;
  const sourceButtons = job.sources
    .map(
      (s) =>
        `<a class="btn btn-secondary btn-sm" href="${esc(s.url)}" target="_blank" rel="noopener noreferrer">Open on ${esc(formatSourceName(s.source))} ↗</a>`
    )
    .join("");

  const matchedChips = job.matched_skills.length
    ? job.matched_skills.map((sk) => `<span class="chip chip-match">${esc(sk)}</span>`).join("")
    : `<span class="muted">No specific CV keyword hits extracted yet.</span>`;

  const missingChips = job.missing_skills.length
    ? job.missing_skills.map((sk) => `<span class="chip chip-missing">${esc(sk)}</span>`).join("")
    : `<span class="muted">No major stretch gaps flagged.</span>`;

  const diffPanel =
    diff_chunks && diff_chunks.length
      ? `
      <div class="panel">
        <h4>JD Diff vs Previous Snapshot ${job.changed_fields.length ? `(Changed: ${esc(job.changed_fields.join(", "))})` : ""}</h4>
        <div class="diff-box">
          ${diff_chunks
            .map(
              (c) =>
                `<div class="diff-line diff-${esc(c.type)}">${c.type === "added" ? "+ " : c.type === "removed" ? "- " : "  "}${esc(c.text)}</div>`
            )
            .join("")}
        </div>
      </div>`
      : "";

  const restoreBtn =
    job.triage_status === "hidden" || job.is_noise
      ? `<button id="act-restore" class="btn btn-success btn-sm">Restore to Active</button>`
      : "";

  const breakdown = job.score_breakdown || {};
  const breakdownItems = [
    ["Skills", breakdown.skill_points || 0],
    ["Track", breakdown.track_points || 0],
    ["YOE", breakdown.seniority_points || 0],
    ["Domain", breakdown.domain_points || 0],
    ["Fresh", breakdown.freshness_points || 0],
  ]
    .map(([label, pts]) => `<span class="chip chip-score">${esc(label)} +${pts}</span>`)
    .join("");
  const penaltyChip =
    (breakdown.penalty_points || 0) > 0
      ? `<span class="chip chip-penalty">Penalty -${breakdown.penalty_points}</span>`
      : "";
  const isSnippetOnly = !job.is_demo && (job.description_text || "").length < 250;
  const enrichBtnHtml = isSnippetOnly
    ? `<button id="act-enrich" class="btn btn-secondary btn-sm">Fetch Full JD</button>`
    : "";

  const recLabel = recCv.label || `${job.primary_track} CV`;
  const recPath = recCv.active_pdf_path || "config/cv/Alex_Wong_CV.pdf";
  const recStatusBadge = recCv.exists
    ? `<span class="badge badge-NEW">Compiled</span>`
    : `<span class="badge badge-UPDATED">Using Master Fallback</span>`;
  const warmLinksHtml = (warmPaths.links || [])
    .map(
      (lnk) =>
        `<a class="btn btn-secondary btn-sm" href="${esc(lnk.url)}" target="_blank" rel="noopener noreferrer">${esc(lnk.label)} ↗</a>`
    )
    .join("");
  const draftsObj = warmPaths.drafts || {};
  const alumniDraft = draftsObj.alumni || "";
  const directDraft = draftsObj.direct || "";

  const snapshotHtml = snapshots
    .map(
      (snap) =>
        `<div class="muted" style="margin-bottom:4px;">[${esc(snap.diff_event)}] ${esc(formatSourceName(snap.source))} · ${formatRelTime(snap.captured_at)} (${esc(snap.captured_at.slice(0, 16))})</div>`
    )
    .join("");

  $("#job-detail-pane").innerHTML = `
    <div class="detail-header">
      <div>
        <div class="badges-row">
          <span class="badge badge-${esc(job.diff_status)}">${esc(job.diff_status)}</span>
          ${job.is_demo ? '<span class="badge badge-DEMO">DEMO</span>' : ""}
          ${job.is_agency ? `<span class="badge badge-AGENCY" title="${esc(job.agency_reason || "Recruitment / staffing agency")}">AGENCY</span>` : ""}
          <span class="chip">${esc(job.primary_track)}</span>
          ${job.work_mode ? `<span class="chip">${esc(job.work_mode)}</span>` : ""}
          ${job.employment_type ? `<span class="chip">${esc(job.employment_type)}</span>` : ""}
        </div>
        <h1 class="detail-title">${esc(job.title)}</h1>
        <div class="detail-company">
          <strong>${esc(job.company)}</strong> · ${esc(job.location)}
          ${job.salary_text ? ` · <span style="color:#86efac">${esc(job.salary_text)}</span>` : ""}
        </div>
        <div class="detail-actions">
          <button id="act-save" class="btn ${job.triage_status === "saved" ? "btn-primary" : "btn-secondary"} btn-sm">
            ${job.triage_status === "saved" ? "Saved ✓" : "Save [s]"}
          </button>
          <button id="act-apply" class="btn ${job.triage_status === "applied" ? "btn-success" : "btn-secondary"} btn-sm">
            ${job.triage_status === "applied" ? "Applied ✓" : "Mark Applied [a]"}
          </button>
          <button id="act-hide" class="btn btn-danger btn-sm">Hide [x]</button>
          ${restoreBtn}
          <button id="act-mute" class="btn btn-ghost btn-sm">Mute ${esc(job.company)}</button>
          ${sourceButtons}
        </div>
      </div>
      <div style="text-align:right">
        <div class="score-pill ${job.fit_score >= 78 ? "score-high" : job.fit_score >= 55 ? "score-mid" : "score-low"}" style="font-size:18px;padding:6px 12px;">
          ${job.fit_score}% Fit
        </div>
        <div class="muted" style="margin-top:6px;">First seen ${formatRelTime(job.first_seen_at)}</div>
        ${job.repost_count > 0 ? `<div class="muted">Reposts caught: ${job.repost_count}</div>` : ""}
      </div>
    </div>

    ${job.noise_reason ? `<div class="noise-banner" style="margin-top:12px;">Filter Reason: ${esc(job.noise_reason)}</div>` : ""}

    <div class="detail-grid">
      <div class="panel">
        <h4>Matched CV Skills</h4>
        <div class="chips">${matchedChips}</div>
        <div class="chips score-chips" style="margin-top:10px;">${breakdownItems}${penaltyChip}</div>
        ${job.score_breakdown && job.score_breakdown.reasons.length ? `<div class="muted" style="margin-top:8px;font-size:12px;">${esc(job.score_breakdown.reasons.join(" · "))}</div>` : ""}
      </div>
      <div class="panel">
        <h4>Stretch / Missing Skills</h4>
        <div class="chips">${missingChips}</div>
      </div>
    </div>

    ${diffPanel}

    <div class="panel">
      <div class="panel-header-row">
        <h4>Conversion &amp; Warm Path</h4>
        <button id="act-build-cvs" class="btn btn-secondary btn-sm">Build Track CVs</button>
      </div>
      <div class="cv-recommend-row">
        <span><strong>Recommended CV:</strong> ${esc(recLabel)}</span>
        ${recStatusBadge}
        <code class="cv-path-code">${esc(recPath)}</code>
      </div>
      ${warmPaths.agency_note ? `<div class="noise-banner" style="margin:8px 0;">${esc(warmPaths.agency_note)}</div>` : ""}
      <div class="warm-links-row" style="margin-top:10px;">
        ${warmLinksHtml || '<span class="muted">No warm-path links generated for this company.</span>'}
      </div>
      ${
        alumniDraft || directDraft
          ? `
      <div class="draft-box" style="margin-top:12px;">
        <div class="draft-controls">
          <span class="field-label" style="margin:0;">Outreach Draft</span>
          <div style="display:flex;gap:6px;align-items:center;">
            <button type="button" class="btn btn-ghost btn-sm draft-tab active" data-draft="alumni">Alumni</button>
            <button type="button" class="btn btn-ghost btn-sm draft-tab" data-draft="direct">Direct</button>
            <button type="button" id="act-copy-draft" class="btn btn-secondary btn-sm">Copy Draft</button>
          </div>
        </div>
        <textarea id="warm-draft-text" rows="3" readonly>${esc(alumniDraft || directDraft)}</textarea>
      </div>`
          : ""
      }
    </div>

    <div class="panel">
      <h4>Application Tracker & Notes</h4>
      <div class="tracker-row">
        <select id="detail-stage">
          <option value="" ${job.application_stage === "" ? "selected" : ""}>Stage: Not Applied</option>
          <option value="applied" ${job.application_stage === "applied" ? "selected" : ""}>Applied</option>
          <option value="oa" ${job.application_stage === "oa" ? "selected" : ""}>Online Assessment</option>
          <option value="interview" ${job.application_stage === "interview" ? "selected" : ""}>Interview</option>
          <option value="offer" ${job.application_stage === "offer" ? "selected" : ""}>Offer</option>
          <option value="rejected" ${job.application_stage === "rejected" ? "selected" : ""}>Rejected</option>
        </select>
        <select id="detail-referral-status" aria-label="Referral status">
          <option value="" ${job.referral_status === "" ? "selected" : ""}>Referral: Not Checked</option>
          <option value="researching" ${job.referral_status === "researching" ? "selected" : ""}>Researching Warm Path</option>
          <option value="messaged" ${job.referral_status === "messaged" ? "selected" : ""}>Messaged Contact</option>
          <option value="referred" ${job.referral_status === "referred" ? "selected" : ""}>Referred ✓</option>
          <option value="no_warm_path" ${job.referral_status === "no_warm_path" ? "selected" : ""}>No Warm Path</option>
        </select>
        <select id="detail-cv-variant" aria-label="CV variant used">
          <option value="" ${job.cv_variant_used === "" ? "selected" : ""}>CV Used: Auto / Master</option>
          <option value="ai_ml" ${job.cv_variant_used === "ai_ml" ? "selected" : ""}>CV: AI / ML</option>
          <option value="data" ${job.cv_variant_used === "data" ? "selected" : ""}>CV: Data</option>
          <option value="analyst" ${job.cv_variant_used === "analyst" ? "selected" : ""}>CV: Analyst</option>
          <option value="consultant" ${job.cv_variant_used === "consultant" ? "selected" : ""}>CV: Consultant</option>
        </select>
        <input id="detail-referral-contact" type="text" placeholder="Referral contact name / link" value="${esc(job.referral_contact || "")}" />
        <button id="act-save-notes" class="btn btn-secondary btn-sm">Save Tracker</button>
      </div>
      <textarea id="detail-notes" rows="3" placeholder="Add tailored CV notes, referral contact, or interview prep...">${esc(job.notes)}</textarea>
    </div>

    <div class="panel">
      <div class="panel-header-row">
        <h4>Job Description</h4>
        ${enrichBtnHtml}
      </div>
      <div class="jd-body">${esc(job.description_text || "No full description captured for this card yet — click Fetch Full JD or the source link above.")}</div>
    </div>

    <div class="panel">
      <h4>Snapshot & Source History</h4>
      ${snapshotHtml}
    </div>
  `;

  $("#act-save").addEventListener("click", () =>
    patchJob(job.id, { triage_status: job.triage_status === "saved" ? "unreviewed" : "saved" })
  );
  $("#act-apply").addEventListener("click", () =>
    patchJob(job.id, { triage_status: "applied", application_stage: job.application_stage || "applied" })
  );
  $("#act-hide").addEventListener("click", () => patchJob(job.id, { triage_status: "hidden" }));
  if ($("#act-restore")) {
    $("#act-restore").addEventListener("click", () =>
      patchJob(job.id, { triage_status: "unreviewed", is_noise: false })
    );
  }
  if ($("#act-enrich")) {
    $("#act-enrich").addEventListener("click", async () => {
      const btn = $("#act-enrich");
      btn.disabled = true;
      btn.textContent = "Fetching…";
      try {
        const res = await api(`/api/jobs/${job.id}/enrich`, { method: "POST" });
        state.selectedDetail = res;
        renderJobDetail(res);
        toast(res.message || `Enrich status: ${res.status}`, res.status === "ok" ? "success" : "info");
        if (res.status === "ok") {
          await Promise.all([loadStats(), loadJobs()]);
        }
      } catch (err) {
        toast(`Enrich failed: ${err.message}`, "error");
        btn.disabled = false;
        btn.textContent = "Fetch Full JD";
      }
    });
  }
  $("#act-mute").addEventListener("click", async () => {
    await api("/api/companies/mute", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ company_name: job.company }),
    });
    toast(`Muted all listings from ${job.company}`, "success");
    await refreshAll();
  });
  $("#act-save-notes").addEventListener("click", () =>
    patchJob(
      job.id,
      {
        application_stage: $("#detail-stage").value,
        referral_status: $("#detail-referral-status").value,
        referral_contact: $("#detail-referral-contact").value,
        cv_variant_used: $("#detail-cv-variant").value,
        notes: $("#detail-notes").value,
      },
      false
    )
  );
  $("#detail-stage").addEventListener("change", () =>
    patchJob(
      job.id,
      {
        triage_status: $("#detail-stage").value ? "applied" : job.triage_status,
        application_stage: $("#detail-stage").value,
      },
      false
    )
  );
  $("#detail-referral-status").addEventListener("change", () =>
    patchJob(job.id, { referral_status: $("#detail-referral-status").value }, false)
  );
  $("#detail-cv-variant").addEventListener("change", () =>
    patchJob(job.id, { cv_variant_used: $("#detail-cv-variant").value }, false)
  );
  if ($("#act-build-cvs")) {
    $("#act-build-cvs").addEventListener("click", async () => {
      const btn = $("#act-build-cvs");
      btn.disabled = true;
      btn.textContent = "Building…";
      try {
        const res = await api("/api/cv/build", { method: "POST" });
        toast(`Compiled ${res.compiled_count}/${(res.built || []).length} track CV PDFs`, "success");
        await selectJob(job.id);
      } catch (err) {
        toast(`Build CVs failed: ${err.message}`, "error");
        btn.disabled = false;
        btn.textContent = "Build Track CVs";
      }
    });
  }
  $$(".draft-tab").forEach((btn) => {
    btn.addEventListener("click", () => {
      $$(".draft-tab").forEach((b) => b.classList.remove("active"));
      btn.classList.add("active");
      const kind = btn.dataset.draft;
      if ($("#warm-draft-text")) {
        $("#warm-draft-text").value = draftsObj[kind] || "";
      }
    });
  });
  if ($("#act-copy-draft")) {
    $("#act-copy-draft").addEventListener("click", async () => {
      const text = $("#warm-draft-text") ? $("#warm-draft-text").value : "";
      if (!text) return;
      await navigator.clipboard.writeText(text);
      toast("Copied outreach draft to clipboard", "success");
    });
  }
}

async function patchJob(jobId, payload, reloadList = true) {
  await api(`/api/jobs/${jobId}`, {
    method: "PATCH",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(payload),
  });
  if (reloadList) {
    await refreshAll();
  } else {
    toast("Saved", "success");
    await loadStats();
  }
}

async function triggerFetch() {
  const btn = $("#btn-fetch");
  btn.disabled = true;
  btn.textContent = "Fetching…";
  try {
    const res = await api("/api/runs/fetch", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({}),
    });
    const sum = res.summary || {};
    const srcNotes = Object.values(sum.sources || {})
      .map((s) => `${formatSourceName(s.source)}:${s.status}(${s.fetched_count})`)
      .join(", ");
    toast(`Fetch ${res.status}: +${sum.new || 0} new, ${sum.repost || 0} reposts [${srcNotes}]`, res.status === "failed" ? "error" : "success");
    await refreshAll();
  } catch (err) {
    toast(`Fetch failed: ${err.message}`, "error");
  } finally {
    btn.disabled = false;
    btn.textContent = "Fetch Latest";
  }
}

async function handleDemoAction() {
  if (state.stats && state.stats.has_demo_data) {
    await api("/api/demo", { method: "DELETE" });
    toast("Cleared demo data", "success");
  } else {
    await api("/api/demo/seed", { method: "POST" });
    toast("Loaded 2-day HK demo diff (Yesterday vs Today)", "success");
    state.tab = "new";
    updateActiveTabUI();
  }
  await refreshAll();
}

function updateActiveTabUI() {
  $$(".tab-btn").forEach((b) => b.classList.toggle("active", b.dataset.tab === state.tab));
  $("#btn-mark-seen").style.display = state.tab === "new" ? "inline-flex" : "none";
}

function openModal(id) {
  $(`#${id}`).classList.remove("hidden");
}

function closeModal(id) {
  $(`#${id}`).classList.add("hidden");
}

async function openImportModal() {
  const res = await api("/api/bookmarklet");
  state.bookmarklet = res.bookmarklet;
  $("#bookmarklet-link").setAttribute("href", res.bookmarklet);
  const linksRow = $("#google-jobs-quick-links");
  if (linksRow) {
    const links = res.google_jobs_links || [];
    linksRow.innerHTML = links.length
      ? links
          .map(
            (item) =>
              `<a class="btn btn-secondary btn-sm" href="${esc(item.url)}" target="_blank" rel="noopener noreferrer">${esc(item.query)} ↗</a>`
          )
          .join("")
      : `<span class="muted">Add queries in Settings to generate Google Jobs quick links.</span>`;
  }
  const big4Row = $("#big4-quick-links");
  if (big4Row) {
    const bLinks = res.big4_links || [];
    big4Row.innerHTML = bLinks
      .map(
        (item) =>
          `<a class="btn btn-secondary btn-sm" href="${esc(item.url)}" target="_blank" rel="noopener noreferrer">${esc(item.firm)} (${esc(item.mode)}) ↗</a>`
      )
      .join("");
  }
  openModal("modal-import");
}

async function openRunsModal() {
  openModal("modal-runs");
  const runs = await api("/api/runs");
  const body = $("#runs-list-body");
  if (!runs.length) {
    body.innerHTML = `<p class="muted">No runs recorded yet.</p>`;
    return;
  }
  body.innerHTML = runs
    .map((r) => {
      const s = r.summary || {};
      const perSource = Object.values(s.sources || {})
        .map(
          (src) =>
            `<div class="muted" style="font-size:12px;">• <strong>${esc(formatSourceName(src.source))}</strong>: ${esc(src.status)} — ${src.fetched_count} fetched (+${src.new_count} new, ${src.repost_count} reposts) ${src.message ? `— ${esc(src.message)}` : ""}</div>`
        )
        .join("");
      return `
        <div class="run-card">
          <div style="display:flex;justify-content:space-between;">
            <strong>#${r.id} · ${esc(r.trigger_type)} (${esc(r.status)}) ${r.is_demo ? "[DEMO]" : ""}</strong>
            <span class="muted">${esc((r.started_at || "").slice(0, 19).replace("T", " "))}</span>
          </div>
          <div style="margin:6px 0;">+${s.new || 0} new · ${s.updated || 0} updated · ${s.repost || 0} reposts · ${s.seen || 0} seen · ${s.filtered_noise || 0} noise · ${s.filtered_stale || 0} stale</div>
          ${perSource}
        </div>
      `;
    })
    .join("");
}

async function openSettingsModal() {
  openModal("modal-settings");
  const [profile, muted] = await Promise.all([api("/api/profile"), api("/api/companies/muted")]);
  state.loadedProfile = profile;
  $("#set-max-age").value = profile.search.max_age_days;
  $("#set-max-yoe").value = profile.filters.max_yoe_allowed;
  $("#set-hide-senior").checked = profile.filters.hide_senior_roles;
  $("#set-hide-noise").checked = profile.filters.hide_noise_roles;
  $("#set-hide-stale").checked = profile.filters.hide_stale_posts;
  $("#set-queries").value = profile.search.queries.map((q) => `${q.query} | ${q.track}`).join("\n");
  if ($("#set-ats-watchlist")) {
    $("#set-ats-watchlist").value = (profile.search.ats_watchlist || [])
      .map((w) => `${w.name} | ${w.platform} | ${w.slug}`)
      .join("\n");
  }
  $("#set-senior-kw").value = profile.filters.senior_title_keywords.join(", ");
  $("#set-noise-kw").value = profile.filters.noise_title_keywords.join(", ");

  const mutedList = $("#muted-companies-list");
  if (!muted.length) {
    mutedList.innerHTML = `<span class="muted">No muted companies.</span>`;
  } else {
    mutedList.innerHTML = muted
      .map(
        (m) =>
          `<span class="chip">${esc(m.company_display)} <button class="btn-unmute" data-comp="${esc(m.company_normalized)}" style="background:none;border:none;color:#fca5a5;cursor:pointer;">×</button></span>`
      )
      .join("");
    $$(".btn-unmute").forEach((btn) => {
      btn.addEventListener("click", async () => {
        await api(`/api/companies/mute/${encodeURIComponent(btn.dataset.comp)}`, { method: "DELETE" });
        toast("Company unmuted", "success");
        await openSettingsModal();
        await refreshAll();
      });
    });
  }
}

async function saveSettings() {
  const profile = state.loadedProfile;
  profile.search.max_age_days = Math.max(1, Number($("#set-max-age").value) || 7);
  profile.filters.max_yoe_allowed = Math.max(0, Number($("#set-max-yoe").value) || 3.5);
  profile.filters.hide_senior_roles = $("#set-hide-senior").checked;
  profile.filters.hide_noise_roles = $("#set-hide-noise").checked;
  profile.filters.hide_stale_posts = $("#set-hide-stale").checked;

  profile.search.queries = $("#set-queries")
    .value.split("\n")
    .map((line) => line.trim())
    .filter(Boolean)
    .map((line) => {
      const [q, tr] = line.split("|").map((s) => s.trim());
      return { query: q, track: tr || "Data" };
    });

  if ($("#set-ats-watchlist")) {
    profile.search.ats_watchlist = $("#set-ats-watchlist")
      .value.split("\n")
      .map((line) => line.trim())
      .filter(Boolean)
      .map((line) => {
        const [name, platform, slug] = line.split("|").map((s) => s.trim());
        return {
          name: name || slug || "Company",
          platform: (platform || "greenhouse").toLowerCase(),
          slug: slug || "",
          enabled: Boolean(slug),
        };
      })
      .filter((entry) => entry.slug);
  }

  profile.filters.senior_title_keywords = $("#set-senior-kw")
    .value.split(",")
    .map((s) => s.trim())
    .filter(Boolean);
  profile.filters.noise_title_keywords = $("#set-noise-kw")
    .value.split(",")
    .map((s) => s.trim())
    .filter(Boolean);

  const res = await api("/api/profile", {
    method: "PUT",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(profile),
  });
  closeModal("modal-settings");
  toast(`Settings saved & ${res.re_evaluated} jobs re-evaluated`, "success");
  await refreshAll();
}

function wireEvents() {
  $$(".tab-btn").forEach((btn) => {
    btn.addEventListener("click", () => {
      state.tab = btn.dataset.tab;
      updateActiveTabUI();
      loadJobs();
    });
  });

  $$("#track-pills .pill").forEach((pill) => {
    pill.addEventListener("click", () => {
      $$("#track-pills .pill").forEach((p) => p.classList.remove("active"));
      pill.classList.add("active");
      state.track = pill.dataset.track;
      loadJobs();
    });
  });

  $("#filter-source").addEventListener("change", (e) => { state.source = e.target.value; loadJobs(); });
  if ($("#filter-employer")) {
    $("#filter-employer").addEventListener("change", (e) => { state.employerType = e.target.value; loadJobs(); });
  }
  $("#filter-age").addEventListener("change", (e) => { state.maxAgeDays = e.target.value; loadJobs(); });
  $("#filter-yoe").addEventListener("change", (e) => { state.maxYoe = e.target.value; loadJobs(); });
  $("#filter-score").addEventListener("change", (e) => { state.minScore = e.target.value; loadJobs(); });
  $("#filter-sort").addEventListener("change", (e) => { state.sort = e.target.value; loadJobs(); });

  let searchTimer = null;
  $("#filter-search").addEventListener("input", (e) => {
    clearTimeout(searchTimer);
    searchTimer = setTimeout(() => {
      state.search = e.target.value;
      loadJobs();
    }, 220);
  });

  $("#btn-fetch").addEventListener("click", triggerFetch);
  if ($("#btn-enrich-missing")) {
    $("#btn-enrich-missing").addEventListener("click", async () => {
      const btn = $("#btn-enrich-missing");
      btn.disabled = true;
      btn.textContent = "Enriching…";
      try {
        const res = await api("/api/jobs/enrich-missing", { method: "POST" });
        toast(
          `Enriched ${res.enriched}/${res.attempted} jobs (${res.unchanged} unchanged, ${res.blocked} blocked)`,
          res.enriched > 0 ? "success" : "info"
        );
        await refreshAll();
      } catch (err) {
        toast(`Enrich failed: ${err.message}`, "error");
      } finally {
        btn.disabled = false;
        btn.textContent = "Enrich Snippets";
      }
    });
  }
  $("#btn-demo-action").addEventListener("click", handleDemoAction);
  $("#btn-open-import").addEventListener("click", openImportModal);
  $("#btn-runs").addEventListener("click", openRunsModal);
  $("#btn-settings").addEventListener("click", openSettingsModal);
  $("#btn-save-settings").addEventListener("click", saveSettings);
  $("#btn-candidate").addEventListener("click", openCandidateModal);
  $("#btn-save-candidate").addEventListener("click", saveCandidateProfile);

  $("#btn-mark-seen").addEventListener("click", async () => {
    const res = await api("/api/jobs/mark-all-seen", { method: "POST" });
    toast(`Cleared ${res.updated} unreviewed jobs to Seen`, "success");
    await refreshAll();
  });

  $$(".btn-close").forEach((btn) => {
    btn.addEventListener("click", () => closeModal(btn.dataset.close));
  });

  $$(".subtab").forEach((btn) => {
    btn.addEventListener("click", () => {
      $$(".subtab").forEach((b) => b.classList.remove("active"));
      $$(".subtab-pane").forEach((p) => p.classList.remove("active"));
      btn.classList.add("active");
      $(`#${btn.dataset.subtab}`).classList.add("active");
    });
  });

  $("#btn-copy-bookmarklet").addEventListener("click", async () => {
    await navigator.clipboard.writeText(state.bookmarklet);
    toast("Copied bookmarklet code to clipboard", "success");
  });

  $("#btn-submit-browser-json").addEventListener("click", async () => {
    try {
      const parsed = JSON.parse($("#paste-browser-json").value);
      const res = await api("/api/ingest/browser", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(parsed),
      });
      $("#paste-browser-json").value = "";
      closeModal("modal-import");
      toast(`Imported ${res.fetched} jobs (+${res.new} new, ${res.repost} reposts)`, "success");
      await refreshAll();
    } catch (err) {
      toast(`Browser capture error: ${err.message}`, "error");
    }
  });

  $("#btn-upload-eml").addEventListener("click", async () => {
    const file = $("#input-eml-file").files[0];
    if (!file) {
      toast("Select an .eml file first", "error");
      return;
    }
    const fd = new FormData();
    fd.append("file", file);
    try {
      const res = await api("/api/ingest/email-upload", { method: "POST", body: fd });
      closeModal("modal-import");
      toast(`Parsed ${res.fetched} jobs from email (+${res.new} new)`, "success");
      await refreshAll();
    } catch (err) {
      toast(err.message, "error");
    }
  });

  $("#btn-submit-email-text").addEventListener("click", async () => {
    try {
      const res = await api("/api/ingest/email-text", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ content: $("#paste-email-text").value }),
      });
      $("#paste-email-text").value = "";
      closeModal("modal-import");
      toast(`Parsed ${res.fetched} jobs from alert text (+${res.new} new)`, "success");
      await refreshAll();
    } catch (err) {
      toast(err.message, "error");
    }
  });

  $("#btn-sync-imap").addEventListener("click", async () => {
    try {
      const res = await api("/api/ingest/imap", { method: "POST" });
      closeModal("modal-import");
      toast(`IMAP sync: ${res.fetched} jobs (+${res.new} new)`, "success");
      await refreshAll();
    } catch (err) {
      toast(err.message, "error");
    }
  });

  document.addEventListener("keydown", async (e) => {
    const tag = (e.target && e.target.tagName) || "";
    if (["INPUT", "TEXTAREA", "SELECT"].includes(tag)) {
      if (e.key === "Escape") e.target.blur();
      return;
    }
    if (e.key === "Escape") {
      $$(".modal").forEach((m) => m.classList.add("hidden"));
      return;
    }
    if (document.querySelector(".modal:not(.hidden)")) return;
    if (e.key === "/") {
      e.preventDefault();
      $("#filter-search").focus();
      return;
    }
    if (!state.jobs.length) return;
    const idx = state.jobs.findIndex((j) => j.id === state.selectedJobId);
    if (e.key === "j") {
      const next = state.jobs[Math.min(state.jobs.length - 1, idx + 1)];
      if (next) selectJob(next.id);
    } else if (e.key === "k") {
      const prev = state.jobs[Math.max(0, idx - 1)];
      if (prev) selectJob(prev.id);
    } else if (e.key === "s" && state.selectedJobId) {
      const cur = state.jobs[idx];
      await patchJob(cur.id, { triage_status: cur.triage_status === "saved" ? "unreviewed" : "saved" });
    } else if (e.key === "a" && state.selectedJobId) {
      await patchJob(state.selectedJobId, { triage_status: "applied", application_stage: "applied" });
    } else if (e.key === "x" && state.selectedJobId) {
      await patchJob(state.selectedJobId, { triage_status: "hidden" });
    } else if (e.key === "o" && state.selectedDetail && state.selectedDetail.job.sources.length) {
      window.open(state.selectedDetail.job.sources[0].url, "_blank", "noopener");
    }
  });
}

async function openCandidateModal() {
  openModal("modal-candidate");
  const data = await api("/api/candidate");
  $("#candidate-file-path").textContent = `File: ${data.path}`;
  $("#candidate-editor").value = data.raw_markdown || "";
  renderCandidateStatusBanner(data.validation);
}

function renderCandidateStatusBanner(validation) {
  const banner = $("#candidate-status-banner");
  const warnings = (validation && validation.warnings) || [];
  const resumeLabel =
    validation && validation.resume_exists ? "resume PDF found" : "resume PDF missing";
  if (validation && validation.ready && !warnings.length) {
    banner.textContent = `Candidate profile ready (${resumeLabel}).`;
  } else {
    banner.innerHTML = `<strong>${validation && validation.ready ? "Ready with warnings" : "Setup needed"}</strong> · ${esc(resumeLabel)}${warnings.length ? `<ul style="margin:6px 0 0;padding-left:18px;">${warnings.map((w) => `<li>${esc(w)}</li>`).join("")}</ul>` : ""}`;
  }
}

async function saveCandidateProfile() {
  const btn = $("#btn-save-candidate");
  btn.disabled = true;
  btn.textContent = "Saving…";
  try {
    const res = await api("/api/candidate", {
      method: "PUT",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ raw_markdown: $("#candidate-editor").value }),
    });
    renderCandidateStatusBanner(res.validation);
    await loadHealth();
    toast("Saved candidate.md", "success");
  } catch (err) {
    toast(`Save failed: ${err.message}`, "error");
  } finally {
    btn.disabled = false;
    btn.textContent = "Save candidate.md";
  }
}

(async function init() {
  wireEvents();
  updateActiveTabUI();
  await Promise.all([loadHealth(), refreshAll()]);
})();
