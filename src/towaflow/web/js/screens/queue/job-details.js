import { api, isAbort, registerStopper } from "../../core/api.js";
import { watch } from "../../core/events.js";
import { h, statusPill } from "../../ui/dom.js";
import { ago, when } from "../../core/format.js";
import { currentWorkspace, inWorkspace } from "../../core/state.js";

// Shared helpers for the full-page Job Detail screen: Workflow log viewer and Task status bar metadata.

const LOG_WINDOW_BYTES = 262144;  // fixed 256 KiB ring-buffer cap for live and finished Workflow log rendering
const LOG_POLL_MS = 500;
const PRE_WORKFLOW_STATES = ["queued", "on_hold", "running", "user_input_required"];
const FINISHED_STATES = ["completed", "failed", "cancelled"];

// "JOB#12", what the header says (the Job's Task is named in the Title field).
export const jobLabel = (job) => `JOB#${job.number}`;

function formatBytes(bytes) {
  if (bytes >= 1024 * 1024) return `${(bytes / (1024 * 1024)).toFixed(1)} MiB`;
  if (bytes >= 1024) return `${(bytes / 1024).toFixed(1)} KiB`;
  return `${bytes} B`;
}

// Strip ANSI/OSC terminal escapes and normalize \r progress overwrites for safe plain-text display.
export function applyConsoleChunk(current, rawChunk) {
  const stripped = rawChunk
    .replace(/\x1b\][^\x07\x1b]*(?:\x07|\x1b\\)/g, "")
    .replace(/\x1b\[[0-?]*[ -/]*[@-~]/g, "")
    .replace(/\x1b[@-Z\\-_]/g, "")
    .replace(/\r\n/g, "\n");
  if (!stripped.includes("\r")) return current + stripped;
  let out = current;
  const segments = stripped.split("\r");
  out += segments[0];
  for (let i = 1; i < segments.length; i++) {
    const nl = out.lastIndexOf("\n");
    out = nl === -1 ? "" : out.slice(0, nl + 1);
    out += segments[i];
  }
  return out;
}

function trimRingBuffer(text, limit = LOG_WINDOW_BYTES) {
  if (text.length <= limit) return { text, overflowed: false };
  const start = text.length - limit;
  const nextNl = text.indexOf("\n", start);
  const cut = nextNl !== -1 && nextNl < text.length - 1 ? nextNl + 1 : start;
  return { text: text.slice(cut), overflowed: true };
}

// The Workflow log: fixed-size ring-buffered console viewer driven by the Job's snapshotted Workflow and state.
// - Pre-workflow states (queued / on_hold / running / user_input_required): waits without polling /logs.
// - Verifying: live-tails /logs until finished.
// - Finished without workflow_result: shows "The Workflow did not run." without calling /logs.
// - Finished with workflow_result: reads /logs once; on 404 shows "Workflow log file is missing." without polling.
export function workflowLog(initialJob, { getJob = null, scrollContainer = null } = {}) {
  const meta = h("div", { class: "workflow-log-meta hidden", "data-testid": "workflow-log-meta", "aria-live": "polite" });
  const pre = h("pre", { class: "log", "data-testid": "job-log", tabindex: "0", "aria-label": "Workflow log" }, "Loading log...");
  const wrap = h("div", { class: "workflow-log-wrap" }, meta, pre);
  let currentJob = initialJob;
  let stopped = false;
  let reading = false;
  let rerun = false;
  let initialized = false;
  let completedRead = false;
  let first = true;  // the first read may run before the element is attached to the document
  let offset = 0;
  let totalBytes = 0;
  let trimmed = false;
  let buffer = "";
  let pendingCR = false;
  let timer = null;
  let unwatch = () => {};

  const latestJob = () => (typeof getJob === "function" ? (getJob() || currentJob) : currentJob);
  const isVerifying = (j) => j?.state === "verifying";
  const isFinished = (j) => Boolean(j && FINISHED_STATES.includes(j.state));

  const clearTimer = () => {
    if (timer !== null) { clearTimeout(timer); timer = null; }
  };

  const stop = () => {
    stopped = true;
    clearTimer();
    unwatch();
  };
  /** @type {any} */ (wrap).stop = stop;

  const paintMeta = () => {
    if (trimmed && totalBytes > 0) {
      meta.textContent = `Showing latest output (${formatBytes(totalBytes)} total)`;
      meta.classList.remove("hidden");
    } else {
      meta.classList.add("hidden");
    }
  };

  const schedulePoll = () => {
    if (stopped || timer !== null) return;
    timer = setTimeout(() => { timer = null; read(); }, LOG_POLL_MS);
  };

  const read = async () => {
    if (stopped) return;
    if (!first && !wrap.isConnected) { stop(); return; }
    first = false;
    const j = latestJob();
    if (!j?.workflow) {
      stop();
      pre.textContent = "The Workflow did not run.";
      return;
    }
    if (PRE_WORKFLOW_STATES.includes(j.state)) {
      clearTimer();
      pre.textContent = "Waiting for Workflow to start…";
      return;
    }
    if (isFinished(j) && !j.workflow_result) {
      stop();
      pre.textContent = "The Workflow did not run.";
      return;
    }
    if (reading) { rerun = true; return; }
    reading = true;
    try {
      const scroller = scrollContainer || pre;
      const atEnd = scroller.scrollTop + scroller.clientHeight >= scroller.scrollHeight - 8;
      const initial = !initialized;
      const path = inWorkspace(j.workspace_name ?? currentWorkspace, "jobs", j.number, "/logs");
      const query = initial
        ? `?source=workflow&tail=true&limit=${LOG_WINDOW_BYTES}`
        : `?source=workflow&offset=${offset}&limit=${LOG_WINDOW_BYTES}`;
      const chunk = await api("GET", `${path}${query}`);
      if (stopped) return;
      if (initial) {
        initialized = true;
        trimmed = chunk.offset > 0;
        buffer = "";
        pendingCR = false;
      }
      totalBytes = chunk.total_bytes;
      offset = chunk.next_offset;
      if (chunk.text) {
        let raw = pendingCR ? "\r" + chunk.text : chunk.text;
        if (!chunk.finished && raw.endsWith("\r")) {
          pendingCR = true;
          raw = raw.slice(0, -1);
        } else {
          pendingCR = false;
        }
        const applied = trimRingBuffer(applyConsoleChunk(buffer, raw));
        buffer = applied.text;
        if (applied.overflowed) trimmed = true;
      } else if (chunk.finished && pendingCR) {
        const applied = trimRingBuffer(applyConsoleChunk(buffer, "\r"));
        buffer = applied.text;
        pendingCR = false;
        if (applied.overflowed) trimmed = true;
      }
      paintMeta();
      pre.textContent = buffer || (chunk.finished ? "Log is empty." : "Waiting for output…");
      if (atEnd || initial) scroller.scrollTop = scroller.scrollHeight;
      if (chunk.finished || isFinished(latestJob())) {
        completedRead = true;
        stop();
      } else {
        schedulePoll();
      }
    } catch (error) {
      if (isAbort(error) || stopped) return;
      const nowJob = latestJob();
      if (error.status === 404 && isVerifying(nowJob)) {
        pre.textContent = "Starting workflow…";
        schedulePoll();
      } else {
        stop();
        if (error.status === 404) {
          pre.textContent = nowJob?.workflow_result ? "Workflow log file is missing." : "The Workflow did not run.";
        } else {
          pre.textContent = error.message;
        }
      }
    } finally {
      reading = false;
      if (rerun && !stopped) { rerun = false; read(); }
    }
  };

  const sync = (nextJob) => {
    if (nextJob) currentJob = nextJob;
    if (stopped) return;
    const j = latestJob();
    if (!j?.workflow) {
      stop();
      pre.textContent = "The Workflow did not run.";
      return;
    }
    if (PRE_WORKFLOW_STATES.includes(j.state)) {
      clearTimer();
      pre.textContent = "Waiting for Workflow to start…";
      return;
    }
    if (isFinished(j)) {
      if (!j.workflow_result) {
        stop();
        pre.textContent = "The Workflow did not run.";
        return;
      }
      if (!completedRead) read();
      return;
    }
    if (isVerifying(j)) read();
  };
  /** @type {any} */ (wrap).sync = sync;

  const startJob = latestJob();
  if (!startJob?.workflow || (isFinished(startJob) && !startJob.workflow_result)) {
    pre.textContent = "The Workflow did not run.";
    return wrap;
  }

  unwatch = watch({ workspace: startJob.workspace_name ?? currentWorkspace, areas: ["jobs"] }, () => {
    if (stopped) return;
    const j = latestJob();
    if (isVerifying(j) || (isFinished(j) && j.workflow_result && !completedRead)) read();
  });
  registerStopper(stop);
  sync(startJob);
  return wrap;
}

function metaChip(kind, fieldName, ref) {
  if (ref && ref.status === "missing") {
    const label = `Missing ${kind} (${ref.name})`;
    return h("span", { class: "job-meta-chip is-missing", "data-field": fieldName, title: label }, label);
  }
  if (ref) {
    const name = kind === "Workflow" ? (ref.display_name || ref.name) : ref.name;
    return h("span", { class: "job-meta-chip", "data-field": fieldName, title: name }, name);
  }
  return h("span", { class: "job-meta-chip is-unset", "data-field": fieldName, title: kind }, kind);
}

// Status bar contents for the Job Detail Task doc-card: Preset & Workflow chips on the left,
// Status pill & local completion timestamp (with full local datetime tooltip) on the right.
export function jobTaskStatusBar(job) {
  const pill = statusPill(job.state);
  pill.setAttribute("data-field", "status");
  const statusNodes = [pill];
  if (job.finished_at) {
    const exact = when(job.finished_at);
    statusNodes.push(h("span", { class: "job-completed-time", "data-field": "finished-at", title: exact === "—" ? null : exact }, ago(job.finished_at)));
  }
  const left = [
    metaChip("Preset", "preset", job.preset),
    metaChip("Workflow", "workflow", job.workflow),
    h("span", { class: "job-task-status" }, ...statusNodes),
  ];
  return { left, right: null };
}
