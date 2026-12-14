"use strict";

const byId = (id) => document.getElementById(id);
const desktopStatus = byId("desktop-status");
const profileForm = byId("profile-form");
const saveProfile = byId("save-profile");
const domainTemplate = byId("domain-template");
const domainRows = byId("domain-rows");
const resumeInput = byId("resume-input");
const chooseResume = byId("choose-resume");
const analyzeResume = byId("analyze-resume");
const startAgent = byId("start-agent");
const stopAgent = byId("stop-agent");
const agentStatus = byId("agent-status");
const connection = byId("connection-status");
const logLines = byId("log-lines");
const terminal = logLines.parentElement;
const applicantCheckbox = byId("applicant-checkbox");
const csrfToken = document.querySelector('meta[name="csrf-token"]').content;
const statusLabels = {
  stopped: "Stopped",
  running: "Running",
  stopping: "Stopping",
  completed: "Completed",
  review_required: "Review required",
  failed: "Run failed",
};
const activeStatuses = new Set(["running", "stopping", "review_required"]);
const profileFields = [
  "first_name", "last_name", "email", "phone", "cover_letter",
  "role", "location", "experience_level", "total_years",
];

let ready = false;
let connected = false;
let savedProfile = false;
let hasResume = false;
let resumeValid = false;
let resumeId = null;
let analysisBusy = false;
let analysisState = "idle";
let jobRevision = 0;
const activeJobTools = new Set();
let linkedAccount = { status: "disconnected", applicant_confirmed: false };
let accountBusy = false;
let accountPoll = null;
let dirty = false;
let profileRevision = 0;
let saving = false;
let uploading = false;
let controlBusy = false;
let runStatus = "loading";
let runId = null;
let lastLogId = 0;
let currentJob = null;
let transferringAttempt = null;

let toastTimer;
function notifyDashboard(message, kind = "success") {
  const toast = byId("dashboard-toast");
  toast.dataset.kind = kind;
  toast.textContent = message;
  clearTimeout(toastTimer);
  toastTimer = setTimeout(() => { toast.textContent = ""; }, 4500);
}

(() => {
  const rail = byId("workspace-navigation");
  const toggle = byId("nav-toggle");
  const close = byId("close-nav");
  const scrim = document.querySelector(".mobile-scrim");
  const small = matchMedia("(max-width:920px)");
  function menu(open, restore = false) {
    rail.classList.toggle("is-open",open);
    toggle.setAttribute("aria-expanded",String(open));
    scrim.hidden = !open;
    document.querySelector(".dashboard-body").inert = open;
    if (open) close.focus();
    else if (restore) toggle.focus();
  }
  toggle.onclick = () => menu(true);
  close.onclick = scrim.onclick = () => menu(false,true);
  small.addEventListener("change", () => menu(false));
  document.addEventListener("keydown", event => {
    if (event.key === "Escape" && !scrim.hidden) menu(false,true);
  });
  const links = [...rail.querySelectorAll("nav a")];
  function mark(link) {
    for (const item of links) {
      if (item === link) item.setAttribute("aria-current","location");
      else item.removeAttribute("aria-current");
    }
    byId("crumb-current").textContent = link.textContent.trim();
  }
  function reveal(hash) {
    const target = byId(hash.slice(1));
    if (!target) return;
    if (target.matches("details")) target.open = true;
    const link = links.find(a => a.hash === hash);
    if (link) mark(link);
  }
  document.addEventListener("click", event => {
    const link = event.target.closest('a[href^="#"]');
    if (!link) return;
    menu(false);
    reveal(link.hash);
    if (rail.contains(link)) {
      const target = byId(link.hash.slice(1));
      target.tabIndex = -1;
      target.focus({preventScroll:true});
    }
  });
  window.addEventListener("hashchange", () => reveal(location.hash));
  reveal(location.hash);
  let ticking = false;
  window.addEventListener("scroll", () => {
    if (ticking) return;
    ticking = true;
    requestAnimationFrame(() => {
      ticking = false;
      const reached = links.map(link => ({link, top:byId(link.hash.slice(1)).getBoundingClientRect().top}))
        .filter(item => item.top < 100).sort((a,b) => b.top-a.top);
      if (reached.length) mark(reached[0].link);
    });
  },{passive:true});
})();

function feedback(id, message = "", kind = "success") {
  const element = byId(id);
  element.textContent = message;
  element.dataset.kind = kind;
  element.hidden = !message;
  if (message && (kind === "error" || ["profile-message","resume-message","fact-status","reuse-status","memory-status"].includes(id))) {
    notifyDashboard(message,kind);
  }
}

async function request(path, method = "GET", body, signal) {
  const headers = {};
  if (method !== "GET") {
    headers["X-Dashboard-Request"] = "1";
    headers["X-CSRF-Token"] = csrfToken;
  }
  if (body && !(body instanceof FormData)) {
    headers["Content-Type"] = "application/json";
    body = JSON.stringify(body);
  }
  const response = await fetch(path, { method, headers, body, signal, cache: "no-store" });
  if (response.status === 401) window.location.assign("/login");
  const payload = await response.json().catch(() => null);
  if (!response.ok || payload === null) {
    throw new Error(payload?.error || "The dashboard could not complete the request.");
  }
  return payload;
}

function browserReady() {
  return !desktopStatus || (connected && linkedAccount.desktop_online && !linkedAccount.desktop_busy &&
    desktopStatus.dataset.torBlocked !== "true");
}

function renderControls() {
  const active = activeStatuses.has(runStatus);
  const accountReady = linkedAccount.status === "connected" && linkedAccount.applicant_confirmed && !linkedAccount.worker_busy;
  saveProfile.disabled = !ready || saving;
  saveProfile.textContent = saving ? "Saving…" : "Save profile";
  byId("add-domain").disabled = !ready || domainRows.children.length >= 40;
  chooseResume.disabled = !ready || uploading;
  chooseResume.textContent = uploading ? "Uploading…" : hasResume ? "Change PDF" : "Upload PDF";
  startAgent.disabled = !ready || !connected || !savedProfile || dirty || !resumeValid ||
    !browserReady() || !accountReady || active || controlBusy || accountBusy || saving || uploading;
  stopAgent.disabled = !active || runStatus === "stopping" || controlBusy;
  agentStatus.dataset.state = runStatus;
  agentStatus.textContent = statusLabels[runStatus] || "Connecting";
  byId("review-message").hidden = runStatus !== "review_required";
  const requirements = byId("agent-requirements");
  requirements.textContent = !savedProfile || dirty ? "Save your profile and job preferences to get started."
    : linkedAccount.status !== "connected" ? "Connect your LinkedIn account before starting the agent."
    : !linkedAccount.applicant_confirmed ? "Confirm your applicant information for this LinkedIn account."
    : !resumeValid ? "Upload a valid PDF resume for your saved profile." : "";
  requirements.hidden = !ready || active || !requirements.textContent;
  renderLinkedIn();
  scheduleAccountPoll();
  renderResumeAnalysis();
  renderJobTools();
  renderCurrentLetterControls();
}

function updateResume(filename, valid, id) {
  if (resumeId !== id) {
    clearResumeAnalysis();
    clearJobTool("cover");
    clearJobTool("compatibility");
  }
  resumeId = id;
  hasResume = Boolean(filename);
  resumeValid = valid === true;
  byId("resume-name").textContent = filename || "No resume selected";
  byId("analysis-resume-name").textContent = filename || "No resume selected";
  byId("compatibility-resume-name").textContent = filename || "No resume selected";
  renderControls();
}

function clearResumeAnalysis() {
  document.dispatchEvent(new CustomEvent("resume-suggestions",{detail:[]}));
  analysisState = "idle";
  byId("analysis-results").hidden = true;
  byId("analysis-skills").replaceChildren();
  byId("analysis-roles").replaceChildren();
  byId("analysis-experience").textContent = "";
  feedback("analysis-message");
}

function renderResumeAnalysis() {
  const status = byId("analysis-status");
  status.dataset.state = analysisBusy ? "running" : analysisState;
  status.textContent = analysisBusy ? "Analyzing…" : {
    idle: "Not analyzed", completed: "Complete", failed: "Failed",
  }[analysisState];
  byId("resume-analysis").setAttribute("aria-busy", String(analysisBusy));
  analyzeResume.disabled = !ready || !resumeId || uploading || analysisBusy;
  analyzeResume.textContent = analysisBusy ? "Analyzing…" : analysisState === "completed" ? "Re-analyze Resume" : "Analyze Resume";
}

function showResumeAnalysis(result) {
  document.dispatchEvent(new CustomEvent("resume-suggestions", {detail: result.suggestions || []}));
  const skills = result.skills.map((skill) => {
    const tag = document.createElement("li");
    tag.textContent = skill;
    return tag;
  });
  byId("analysis-skills").replaceChildren(...skills);
  byId("analysis-no-skills").hidden = skills.length > 0;

  const roles = result.roles.map((role) => {
    const card = document.createElement("li");
    const title = document.createElement("span");
    title.textContent = role;
    const button = document.createElement("button");
    button.type = "button";
    button.className = "button secondary small";
    button.textContent = "Use This Role";
    button.setAttribute("aria-label", "Use This Role for " + role);
    button.addEventListener("click", () => {
      profileForm.elements.role.value = role;
      recordEdit();
      feedback("profile-message", "Target role updated. Save your profile to keep this change.");
      profileForm.elements.role.focus();
    });
    card.append(title, button);
    return card;
  });
  byId("analysis-roles").replaceChildren(...roles);
  byId("analysis-experience").textContent = result.experience_level;
  byId("analysis-results").hidden = false;
  analysisState = "completed";
}

async function refreshAnalysisResume(expectedId) {
  const result = await request("/api/settings");
  if (resumeId === expectedId && result.resume_id !== expectedId) {
    updateResume(result.resume, result.resume_valid, result.resume_id);
  }
}

window.addEventListener("focus", () => {
  if (ready && (analysisBusy || analysisState === "completed" || activeJobTools.size ||
      !byId("cover-tool-results").hidden || !byId("compatibility-tool-results").hidden)) {
    // A different dashboard tab may have replaced the saved file.
    refreshAnalysisResume(resumeId).catch(() => {});
  }
});

analyzeResume.addEventListener("click", async () => {
  if (!resumeId || analysisBusy || uploading) return;
  const requestedResumeId = resumeId;
  analysisBusy = true;
  feedback("analysis-message");
  renderResumeAnalysis();
  try {
    const result = await request("/api/resume/analysis?structured=1", "POST");
    if (requestedResumeId !== resumeId) return;
    if (resumeId !== result.resume_id) await refreshAnalysisResume(requestedResumeId);
    if (resumeId === result.resume_id) showResumeAnalysis(result);
  } catch (error) {
    if (requestedResumeId === resumeId) {
      clearResumeAnalysis();
      analysisState = "failed";
      feedback("analysis-message", error.message, "error");
    }
  } finally {
    analysisBusy = false;
    renderResumeAnalysis();
  }
});

function clearJobTool(tool) {
  byId(tool + "-tool-results").hidden = true;
  feedback(tool + "-tool-message");
  if (tool === "cover") {
    byId("generated-letter").value = "";
    byId("review-letter").checked = false;
    byId("letter-skills").replaceChildren();
  } else {
    byId("compatibility-percentage").textContent = "";
    byId("compatibility-band").textContent = "";
    byId("compatibility-progress").value = 0;
    byId("matching-skills").replaceChildren();
    byId("unmatched-skills").replaceChildren();
  }
}

function renderJobTools() {
  const coverBusy = activeJobTools.has("cover");
  const compatibilityBusy = activeJobTools.has("compatibility");
  const showingLetter = !byId("cover-tool-results").hidden;
  const available = ready && Boolean(resumeId) && !uploading;
  const canGenerate = available && savedProfile && !coverBusy;
  const reviewed = showingLetter && byId("review-letter").checked &&
    Boolean(byId("generated-letter").value.trim());
  byId("cover-tool").setAttribute("aria-busy", String(coverBusy));
  byId("compatibility-tool").setAttribute("aria-busy", String(compatibilityBusy));
  byId("generate-letter").hidden = showingLetter;
  byId("generate-letter").disabled = !canGenerate;
  byId("generate-letter").textContent = coverBusy ? "Generating…" : "Generate Cover Letter";
  byId("regenerate-letter").hidden = !showingLetter;
  byId("regenerate-letter").disabled = !canGenerate;
  byId("copy-letter").disabled = byId("use-letter").disabled = !available || !reviewed || coverBusy;
  byId("check-compatibility").disabled = !available || compatibilityBusy;
  byId("check-compatibility").textContent = compatibilityBusy ? "Checking…" : "Check Compatibility";
}

function renderSkillTags(listId, emptyId, skills) {
  byId(listId).replaceChildren(...skills.map((skill) => {
    const tag = document.createElement("li");
    tag.textContent = skill;
    return tag;
  }));
  byId(emptyId).hidden = skills.length > 0;
}

function showCoverLetter(result) {
  const draft = byId("generated-letter");
  draft.value = result.letter;
  draft.setSelectionRange(0, 0);
  draft.scrollTop = 0;
  renderSkillTags("letter-skills", "letter-no-skills", result.skills);
  feedback("cover-tool-message", "Draft generated. Review it before copying or using it.");
}

function renderAssessment(container, assessment) {
  container.querySelector(".assessment-details")?.remove();
  if (!assessment) return;
  const box = document.createElement("div");
  box.className = "assessment-details";
  const lines = [assessment.score === null ? "No recognized requirements to score." : "Requirement coverage: " + assessment.score + "%", assessment.method];
  for (const row of assessment.criteria) {
    lines.push(row.group + " · " + (row.supported ? "Supported" : "Evidence needed") + " · " + row.criterion);
    if (row.evidence) lines.push(row.evidence);
  }
  for (const item of assessment.related) lines.push("Related " + item.source + " · " + item.text);
  box.textContent = lines.join("\n");
  container.prepend(box);
}

function renderOverlap(result, prefix = "") {
  const { score, matching_skills: matching, unmatched_skills: unmatched } = result;
  const band = score >= 80 ? "high" : score >= 50 ? "moderate" : "low";
  const hasSkills = matching.length + unmatched.length > 0;
  const badge = byId(prefix + "compatibility-band");
  badge.dataset.state = hasSkills ? band : "empty";
  badge.textContent = hasSkills ? {
    high: "High skill overlap", moderate: "Moderate skill overlap", low: "Low skill overlap",
  }[band] : "No detected skills";
  byId(prefix + "compatibility-percentage").textContent = new Intl.NumberFormat(undefined, {
    maximumFractionDigits: 2,
  }).format(score) + "%";
  byId(prefix + "compatibility-progress").value = score;
  renderSkillTags(prefix + "matching-skills", prefix + "no-matching-skills", matching);
  renderSkillTags(prefix + "unmatched-skills", prefix + "no-unmatched-skills", unmatched);
  return hasSkills ? "" : "No technical skills were detected in this resume. There are no keywords to compare.";
}

async function runJobTool(tool) {
  const isCover = tool === "cover";
  if (!resumeId || uploading || activeJobTools.has(tool) || (isCover && !savedProfile)) return;
  const revision = jobRevision;
  const expectedResumeId = resumeId;
  const path = isCover ? "/api/cover-letter" : "/api/job-compatibility?hybrid=1";
  const details = {
    company: byId("tool-company").value,
    title: byId("tool-title").value,
    description: byId("tool-description").value,
  };
  activeJobTools.add(tool);
  clearJobTool(tool);
  renderJobTools();
  try {
    const result = await request(path, "POST", details);
    if (revision !== jobRevision || expectedResumeId !== resumeId) return;
    if (result.resume_id !== resumeId) await refreshAnalysisResume(expectedResumeId);
    if (revision !== jobRevision || result.resume_id !== resumeId) return;
    byId(tool + "-tool-results").hidden = false;
    if (isCover) showCoverLetter(result);
    else {
      feedback("compatibility-tool-message", renderOverlap(result));
      renderAssessment(byId("compatibility-tool-results"), result.assessment);
    }
  } catch (error) {
    if (revision === jobRevision && expectedResumeId === resumeId) {
      feedback(tool + "-tool-message", error.message, "error");
    }
  } finally {
    activeJobTools.delete(tool);
    renderJobTools();
  }
}

byId("job-tool-fields").addEventListener("input", () => {
  jobRevision += 1;
  clearJobTool("cover");
  clearJobTool("compatibility");
  renderJobTools();
});
byId("generate-letter").addEventListener("click", () => runJobTool("cover"));
byId("regenerate-letter").addEventListener("click", () => runJobTool("cover"));
byId("check-compatibility").addEventListener("click", () => runJobTool("compatibility"));
byId("generated-letter").addEventListener("input", () => {
  byId("review-letter").checked = false;
  feedback("cover-tool-message");
  renderJobTools();
});
byId("review-letter").addEventListener("change", renderJobTools);
byId("copy-letter").addEventListener("click", async () => {
  const draft = byId("generated-letter");
  const letter = draft.value;
  try {
    await navigator.clipboard.writeText(letter);
    if (draft.value === letter) feedback("cover-tool-message", "Cover letter copied.");
  } catch {
    if (draft.value !== letter) return;
    draft.focus();
    draft.select();
    feedback("cover-tool-message", "Clipboard access is unavailable. Copy the selected text to continue.", "error");
  }
});
byId("use-letter").addEventListener("click", () => {
  const field = profileForm.elements.cover_letter;
  field.value = byId("generated-letter").value.trim();
  recordEdit();
  feedback("profile-message", "Cover letter updated. Save your profile to keep this change.");
  field.focus();
});

function renderCurrentJob(next) {
  if (next?.attempt_id !== currentJob?.attempt_id || Boolean(next?.assessment) !== Boolean(currentJob?.assessment)) {
    renderAssessment(byId("current-match"),next?.assessment);
  }
  const previous = currentJob;
  const changed = next?.attempt_id !== previous?.attempt_id;
  currentJob = next;
  const job = next?.job;
  const draft = byId("current-letter-draft");
  const reviewed = byId("current-letter-reviewed");
  if (changed || (!previous?.draft && next?.draft)) {
    draft.value = next?.draft || "";
    draft.setSelectionRange(0, 0);
    draft.scrollTop = 0;
    reviewed.checked = false;
    feedback("current-letter-feedback");
  }
  if (changed && !next?.match) {
    byId("current-compatibility-percentage").textContent = "";
    byId("current-compatibility-band").textContent = "";
    byId("current-compatibility-progress").value = 0;
    byId("current-matching-skills").replaceChildren();
    byId("current-unmatched-skills").replaceChildren();
  }
  if (next?.letter_state !== previous?.letter_state && !changed) feedback("current-letter-feedback");

  const idleMessage = runStatus === "running"
    ? "Waiting for the agent to select a job in your browser."
    : "Start the agent to view current job details, resume compatibility and a personalized cover letter.";
  byId("current-job-message").textContent = next ? next.message || "" : idleMessage;
  byId("current-job-message").hidden = next && !next.message;
  const status = byId("current-job-status");
  status.hidden = !next;
  status.textContent = runStatus === "stopping" && next ? "Stopping" : next?.status || "";
  status.dataset.state = { Submitted: "completed", Failed: "failed", "Review required": "review_required" }[status.textContent] || "";
  byId("current-job-details").hidden = !job;
  byId("current-job-title").textContent = job?.title || (job?.id ? "LinkedIn job " + job.id : "");
  byId("current-job-company").textContent = job?.company || "";
  byId("current-job-location").textContent = job?.location || "";
  const link = byId("current-job-url");
  link.hidden = !job?.url;
  if (job?.url) link.href = job.url;
  else link.removeAttribute("href");
  byId("current-job-results").hidden = !job?.url;
  byId("current-match").hidden = !next?.match;
  if (next?.match && (changed || !previous?.match)) {
    byId("current-match-note").textContent = renderOverlap(next.match, "current-") ||
      "Percentage of detected resume skills found in the job description.";
  } else if (!next?.match) {
    byId("current-match-note").textContent = next?.match_note || "";
  }
  byId("current-letter").hidden = !next?.draft;
  byId("current-letter-note").textContent = next?.letter_note || "";
  renderCurrentLetterControls();
}

function renderCurrentLetterControls() {
  const draft = byId("current-letter-draft");
  const reviewed = byId("current-letter-reviewed");
  const state = currentJob?.letter_state;
  const sending = currentJob && transferringAttempt === currentJob.attempt_id;
  const editable = currentJob?.draft && (state === "waiting" || state === "ready") && !sending;
  reviewed.disabled = !editable;
  draft.readOnly = state === "queued" || state === "filled" || Boolean(sending);
  const transfer = byId("transfer-letter");
  transfer.disabled = !editable || !connected || runStatus !== "review_required" ||
    state !== "ready" || !reviewed.checked || !draft.value.trim();
  transfer.textContent = sending || state === "queued" ? "Transferring…" : "Fill Cover Letter in your browser";
}

byId("current-letter-draft").addEventListener("input", () => {
  byId("current-letter-reviewed").checked = false;
  feedback("current-letter-feedback");
  renderCurrentLetterControls();
});
byId("current-letter-reviewed").addEventListener("change", renderCurrentLetterControls);
byId("transfer-letter").addEventListener("click", async () => {
  if (byId("transfer-letter").disabled) return;
  const attempt = currentJob.attempt_id;
  transferringAttempt = attempt;
  feedback("current-letter-feedback");
  renderCurrentLetterControls();
  try {
    await request("/api/current-job/cover-letter", "POST", {
      run_id: runId, attempt_id: attempt, job_id: currentJob.job.id,
      reviewed: byId("current-letter-reviewed").checked, letter: byId("current-letter-draft").value,
    });
  } catch (error) {
    if (currentJob?.attempt_id === attempt) feedback("current-letter-feedback", error.message, "error");
  } finally {
    if (transferringAttempt === attempt) transferringAttempt = null;
    renderCurrentLetterControls();
  }
});

function updateExperienceMode() {
  const total = profileForm.elements.total_years;
  const fresher = profileForm.elements.experience_level.value === "fresher";
  if (fresher) {
    total.value = "0";
  } else if (total.readOnly) {
    total.value = "";
  }
  total.readOnly = fresher;
}

function recordEdit() {
  dirty = true;
  profileRevision += 1;
  feedback("profile-message");
  renderControls();
}

function addDomain(data = {}, focus = false) {
  const row = domainTemplate.content.firstElementChild.cloneNode(true);
  const domain = row.querySelector(".domain-name");
  domain.value = data.domain ?? "";
  row.querySelector(".domain-years").value = data.years ?? "";
  row.querySelector("button").addEventListener("click", () => {
    row.remove();
    recordEdit();
    renderControls();
    byId("add-domain").focus();
  });
  domainRows.append(row);
  renderControls();
  if (focus) domain.focus();
}

function readProfile() {
  const profile = {};
  for (const name of profileFields) {
    profile[name] = profileForm.elements[name].value.trim();
  }
  profile.domains = [...domainRows.children].map((row) => ({
    domain: row.querySelector(".domain-name").value.trim(),
    years: row.querySelector(".domain-years").value,
  }));
  return profile;
}

async function loadSettings() {
  try {
    const { profile, resume, resume_id, resume_valid, account } = await request("/api/settings");
    for (const name of profileFields) {
      profileForm.elements[name].value = profile[name] ?? "";
    }
    for (const row of profile.domains) addDomain(row);
    savedProfile = Boolean(profile.first_name && profile.last_name);
    updateExperienceMode();
    ready = true;
    updateLinkedIn(account);
    updateResume(resume, resume_valid, resume_id);
  } catch (error) {
    byId("resume-name").textContent = "Could not load resume details";
    byId("analysis-resume-name").textContent = "Could not load resume details";
    byId("compatibility-resume-name").textContent = "Could not load resume details";
    feedback("agent-message", error.message, "error");
  }
}

profileForm.addEventListener("input", recordEdit);
profileForm.elements.experience_level.addEventListener("change", updateExperienceMode);
byId("add-domain").addEventListener("click", () => {
  addDomain({}, true);
  recordEdit();
});

profileForm.addEventListener("submit", async (event) => {
  event.preventDefault();
  if (!ready || saving) return;
  const revision = profileRevision;
  saving = true;
  feedback("profile-message");
  renderControls();
  try {
    const response = await request("/api/profile", "PUT", readProfile());
    savedProfile = true;
    dirty = profileRevision !== revision;
    resumeValid = response.resume_valid === true;
    updateLinkedIn(response.account);
    feedback("profile-message", dirty ? "Profile saved. New edits are pending." : response.message);
  } catch (error) {
    feedback("profile-message", error.message, "error");
  } finally {
    saving = false;
    renderControls();
  }
});

chooseResume.addEventListener("click", () => {
  if (!savedProfile || dirty) {
    feedback("resume-message", "Save your profile before uploading a resume.", "error");
    return;
  }
  resumeInput.click();
});

resumeInput.addEventListener("change", async () => {
  const file = resumeInput.files[0];
  if (!file) return;
  const body = new FormData();
  body.set("resume", file);
  uploading = true;
  feedback("resume-message");
  renderControls();
  try {
    const response = await request("/api/resume", "POST", body);
    updateResume(response.resume, response.resume_valid, response.resume_id);
    feedback("resume-message", response.message);
  } catch (error) {
    feedback("resume-message", error.message, "error");
  } finally {
    resumeInput.value = "";
    uploading = false;
    renderControls();
  }
});

async function controlAgent(action) {
  controlBusy = true;
  feedback("agent-message");
  renderControls();
  const initialRun = runId;
  const initialStatus = runStatus;
  try {
    await request("/api/" + action, "POST");
    if (runId === initialRun && runStatus === initialStatus) {
      runStatus = action === "start" ? "running" : "stopping";
    }
  } catch (error) {
    feedback("agent-message", error.message, "error");
  } finally {
    controlBusy = false;
    renderControls();
  }
}

startAgent.addEventListener("click", () => {
  if (!savedProfile || dirty) {
    feedback("agent-message", "Save your profile before starting the agent.", "error");
  } else if (!resumeValid) {
    feedback("agent-message", "Upload a valid PDF resume before starting the agent.", "error");
  } else if (!linkedAccount.applicant_confirmed) {
    feedback("agent-message", "Connect LinkedIn and confirm your saved applicant information.", "error");
  } else {
    controlAgent("start");
  }
});
stopAgent.addEventListener("click", () => controlAgent("stop"));

byId("open-job-agent")?.addEventListener("click", () => {
  byId("companion-help").hidden = false;
});

function updateLinkedIn(account) {
  if (desktopStatus && typeof account.desktop_online === "boolean") {
    desktopStatus.textContent = desktopStatus.dataset.torBlocked === "true"
      ? "Tor is required. Check LinkedIn privacy in the Job Agent app before connecting."
      : account.desktop_busy ? "Browser busy. Wait for the current workflow to finish."
      : account.desktop_online ? "Personal browser online." : "Open the companion and sign in there to use your browser.";
  }
  if (account.stream_id === linkedAccount.stream_id && account.revision < linkedAccount.revision) {
    renderControls();
    return false;
  }
  if (linkedAccount.generation !== account.generation || account.applicant_confirmed) {
    applicantCheckbox.checked = false;
  }
  if (linkedAccount.status === "connecting" && account.status === "disconnected") {
    feedback("linkedin-message", "LinkedIn login was not verified. See Live activity for details.", "error");
  } else if (linkedAccount.status === "connecting" && account.status === "connected") {
    feedback("linkedin-message", "LinkedIn account verified.");
  }
  linkedAccount = account;
  renderControls();
  return true;
}

function shouldPollAccount() {
  return !desktopStatus && ready && (!connected || linkedAccount.status === "connecting" || linkedAccount.worker_busy || accountBusy);
}

function scheduleAccountPoll() {
  if (accountPoll !== null || !shouldPollAccount()) return;
  accountPoll = setTimeout(async () => {
    try {
      if (shouldPollAccount()) {
        const previousStream = linkedAccount.stream_id;
        const { account } = await request("/api/linkedin/status", "GET", undefined, AbortSignal.timeout(4000));
        if (linkedAccount.stream_id === previousStream || linkedAccount.stream_id === account.stream_id) {
          updateLinkedIn(account);
        }
      }
    } catch {
      // Keep the last server status and retry while the live stream is unavailable or sign-in is active.
    } finally {
      accountPoll = null;
      scheduleAccountPoll();
    }
  }, 1800);
}

function renderLinkedIn() {
  const verified = linkedAccount.status === "connected";
  const signingIn = linkedAccount.status === "connecting";
  const status = byId("linkedin-status");
  status.dataset.state = linkedAccount.status;
  status.textContent = verified ? "Connected" : signingIn ? "Connecting" : "Disconnected";
  byId("linkedin-name").textContent = verified ? linkedAccount.name || "Account verified in your browser."
    : "Sign in directly through your browser.";
  byId("linkedin-instructions").hidden = !signingIn;
  byId("linkedin-connect").hidden = verified || signingIn;
  byId("linkedin-switch").hidden = !verified;
  byId("linkedin-disconnect").hidden = !verified && !signingIn;
  byId("linkedin-connect").disabled = !browserReady() || !ready || accountBusy || linkedAccount.worker_busy || verified || signingIn;
  byId("linkedin-switch").disabled = !browserReady() || !ready || accountBusy || !verified;
  byId("linkedin-disconnect").disabled = !ready || accountBusy || (!verified && !signingIn);
  byId("applicant-confirmation").hidden = !verified || linkedAccount.applicant_confirmed;
  applicantCheckbox.disabled = !savedProfile || dirty || saving || linkedAccount.worker_busy;
  byId("confirm-applicant").disabled = accountBusy || applicantCheckbox.disabled || !applicantCheckbox.checked;
}

async function controlLinkedIn(action, body) {
  const previousStream = linkedAccount.stream_id;
  accountBusy = true;
  feedback("linkedin-message");
  renderControls();
  try {
    const response = await request("/api/linkedin/" + action, "POST", body);
    if ((linkedAccount.stream_id === previousStream || linkedAccount.stream_id === response.account.stream_id)
        && updateLinkedIn(response.account)) {
      feedback("linkedin-message", response.message);
    } else if (action === "confirm" || action === "disconnect") {
      feedback("linkedin-message", response.message);
    }
  } catch (error) {
    feedback("linkedin-message", error.message, "error");
  } finally {
    accountBusy = false;
    renderControls();
  }
}

for (const action of ["connect", "switch", "disconnect"]) {
  byId("linkedin-" + action).addEventListener("click", () => controlLinkedIn(action));
}
applicantCheckbox.addEventListener("change", renderControls);
byId("confirm-applicant").addEventListener("click", () => controlLinkedIn("confirm", {
  confirmed: applicantCheckbox.checked, generation: linkedAccount.generation,
}));

function appendLogs(entries) {
  const follow = terminal.scrollHeight - terminal.scrollTop - terminal.clientHeight < 40;
  const batch = document.createDocumentFragment();
  for (const entry of entries) {
    if (entry.id <= lastLogId) continue;
    lastLogId = entry.id;
    const line = document.createElement("div");
    line.className = "log-line";
    line.textContent = entry.text;
    if (/❌|Status: FAILED/.test(entry.text)) line.dataset.tone = "error";
    if (/⚠️|REVIEW REQUIRED|Unresolved experience/.test(entry.text)) line.dataset.tone = "warn";
    if (/✅|Answered experience/.test(entry.text)) line.dataset.tone = "success";
    batch.append(line);
  }
  logLines.append(batch);
  while (logLines.children.length > 500) logLines.firstElementChild.remove();
  byId("log-empty").hidden = logLines.children.length > 0;
  if (follow) terminal.scrollTop = terminal.scrollHeight;
}

function connectAgentEvents() {
  const events = new EventSource("/api/events");
  events.onopen = () => {
    connected = true;
    connection.textContent = "Live";
    connection.dataset.connected = "true";
    renderControls();
  };
  events.onerror = () => {
    connected = false;
    connection.textContent = "Reconnecting";
    connection.dataset.connected = "false";
    renderControls();
  };
  events.onmessage = ({ data }) => applySnapshot(JSON.parse(data));
}

function applySnapshot(snapshot) {
  if (snapshot.run_id !== runId || snapshot.account.stream_id !== linkedAccount.stream_id) {
    runId = snapshot.run_id;
    lastLogId = 0;
    logLines.replaceChildren();
  }
  runStatus = snapshot.status;
  if (snapshot.ai_activity) byId("screen-status").textContent = snapshot.ai_activity;
  renderCurrentJob(snapshot.current_job);
  document.dispatchEvent(new CustomEvent("screening-context", {detail: snapshot.current_job}));
  for (const [key, value] of Object.entries(snapshot.stats)) byId("stat-" + key).textContent = value;
  appendLogs(snapshot.logs);
  updateLinkedIn(snapshot.account);
}

async function pollActivity() {
  const query = new URLSearchParams({run: runId, after: lastLogId, stream: linkedAccount.stream_id || ""});
  try {
    const snapshot = await request("/api/events?" + query, "GET", undefined, AbortSignal.timeout(10000));
    connected = true;
    applySnapshot(snapshot);
  } catch {
    connected = false;
    renderControls();
  }
  connection.textContent = connected ? "Live" : "Reconnecting";
  connection.dataset.connected = String(connected);
  setTimeout(pollActivity, connected ? 1200 : 3000);
}

if (desktopStatus) pollActivity();
else connectAgentEvents();
loadSettings();
