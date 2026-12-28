import { h, icon } from "../../ui/dom.js";
import { formatToolRequest, formatToolResponse } from "./tool-log-logic.js";

export { formatToolRequest, formatToolResponse };

// How an Agent's tool calls are shown: one row per call inside a rounded card, folded under a summary with total and
// failed counts. A row is `[tool] [title] [chevron] [badge]`; when the call kept its request or response, the row
// opens to show them in tinted Request / Response boxes with simple JSON unwrapping.
// A call is { call_id, tool, title, status, input?, output? }; live events carry input when available, and saved calls add output.
const FAILED = new Set(["failed", "error"]);
const RUNNING = new Set(["pending", "in_progress"]);
const STOPPED = new Set(["ended", "cancelled"]);
const BADGE = { failed: "failed", error: "failed" };
const QUESTION_TOOL_RE = /(?:^|__|:|\/|\.)(ask_question|ask_user|ask_user_question|askuserquestion)$/i;

// Question-asking tools are represented by the dedicated question card and answered-question log,
// so omit them from tool groups unless they failed.
export function isHiddenToolCall(call) {
  if (!call || FAILED.has(call.status)) return false;
  const name = typeof call.tool === "string" ? call.tool.trim() : "";
  return Boolean(name && QUESTION_TOOL_RE.test(name));
}

const chevron = () => h("span", { class: "tool-chevron", "aria-hidden": "true" }, icon("chevron"));

function head(call, expandable) {
  const title = call.title && call.title !== call.tool ? call.title : "";
  return [
    h("code", { class: "tool-name" }, call.tool || "tool"),
    title ? h("span", { class: "tool-title" }, title) : null,
    expandable ? chevron() : null,
    BADGE[call.status] ? h("span", { class: "tool-badge", "data-testid": "tool-badge" }, BADGE[call.status]) : null,
  ];
}

const ioBox = (label, text) => h("div", { class: "tool-io-box", "data-testid": `tool-io-${label.toLowerCase()}` },
  h("div", { class: "tool-io-label" }, label),
  h("pre", { class: "tool-box" }, text));

export function toolRow(call) {
  const cls = `tool-row tool-${call.status || "ended"}`;
  const attrs = { class: cls, "data-testid": "tool-row", ...(call.call_id ? { "data-call-id": call.call_id } : {}) };
  const hasIo = Boolean(call.input || call.output);
  if (!hasIo) return h("div", attrs, h("div", { class: "tool-head" }, ...head(call, false)));
  return h("details", attrs,
    h("summary", { class: "tool-head" }, ...head(call, true)),
    h("div", { class: "tool-io" },
      ...(call.input ? [ioBox("Request", formatToolRequest(call.input))] : []),
      ...(call.output ? [ioBox("Response", formatToolResponse(call.output))] : [])));
}

function summaryParts(calls, live) {
  const failedCount = calls.filter((c) => FAILED.has(c.status)).length;
  const running = calls.filter((c) => RUNNING.has(c.status));
  const total = calls.length;
  const active = live || running.length > 0;
  const stopped = !active && calls.some((c) => STOPPED.has(c.status));
  const labelText = `${active ? "Using tools" : "Used tools"} (${total})`;
  const nodes = [
    active ? h("span", { class: "tool-running-state", "data-testid": "tool-running-state", "aria-hidden": "true" }) : null,
    h("span", { class: "tool-group-label", "data-testid": "tool-group-label" }, labelText),
    failedCount > 0 ? h("span", { class: "tool-fail-badge", "data-testid": "tool-fail-badge" }, `${failedCount} failed`) : null,
    stopped ? h("span", { class: "tool-stop-badge", "data-testid": "tool-stop-badge" }, "Stopped") : null,
    chevron(),
  ].filter(Boolean);
  return { failedCount, running, stopped, nodes };
}

export function syncToolGroupSummary(group, calls, { live = false } = {}) {
  const { failedCount, running, stopped, nodes } = summaryParts(calls, live);
  group.classList.toggle("has-failed", failedCount > 0);
  group.classList.toggle("all-failed", calls.length > 0 && failedCount === calls.length);
  group.classList.toggle("is-running", live || running.length > 0);
  group.classList.toggle("is-stopped", stopped);
  const summary = group.querySelector(":scope > summary");
  if (summary) summary.replaceChildren(...nodes);
}

// `calls` run one after another and are always one group, from the first call on, so a group is built once and only
// grows: it is never wrapped again, and what the person opened stays open. Groups start collapsed until opened.
export function toolGroup(calls, { live = false } = {}) {
  const { failedCount, running, stopped, nodes } = summaryParts(calls, live);
  const attrs = {
    class: "log-line tool-group"
      + (failedCount > 0 ? " has-failed" : "")
      + (calls.length > 0 && failedCount === calls.length ? " all-failed" : "")
      + (live || running.length ? " is-running" : "")
      + (stopped ? " is-stopped" : ""),
    "data-testid": "tool-group",
  };
  return h("details", attrs,
    h("summary", null, ...nodes),
    h("div", { class: "tool-rows" }, ...calls.map(toolRow)));
}

// More calls for a group that is already on the screen: only their rows are added and the summary counts update.
export function appendToolRows(group, newCalls, allCalls) {
  if (!newCalls.length) return;
  syncToolGroupSummary(group, allCalls, { live: false });
  group.querySelector(":scope > .tool-rows").append(...newCalls.map(toolRow));
}

// Reconcile a group's rows in-place by call_id (preserving open/closed state on both the group and individual rows).
export function syncToolRows(group, calls, { live = false } = {}) {
  syncToolGroupSummary(group, calls, { live });
  const rowsEl = group.querySelector(":scope > .tool-rows");
  if (!rowsEl) return;
  const existing = new Map();
  for (const child of rowsEl.children) {
    const id = child.getAttribute("data-call-id");
    if (id) existing.set(id, child);
  }
  const desired = calls.map((call) => {
    const next = toolRow(call);
    const prev = call.call_id ? existing.get(call.call_id) : null;
    if (prev) {
      if (prev instanceof HTMLDetailsElement && next instanceof HTMLDetailsElement) next.open = prev.open;
      const prevKey = prev.getAttribute("data-render-key");
      const nextKey = `${call.status || ""}|${call.tool || ""}|${call.title || ""}|${call.input || ""}|${call.output || ""}`;
      next.setAttribute("data-render-key", nextKey);
      if (prevKey === nextKey) return prev;
    } else {
      next.setAttribute("data-render-key", `${call.status || ""}|${call.tool || ""}|${call.title || ""}|${call.input || ""}|${call.output || ""}`);
    }
    return next;
  });
  let same = desired.length === rowsEl.children.length;
  for (let i = 0; same && i < desired.length; i++) {
    if (rowsEl.children[i] !== desired[i]) same = false;
  }
  if (!same) rowsEl.replaceChildren(...desired);
}
