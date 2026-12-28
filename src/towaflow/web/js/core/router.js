// Hash-route parsing, URL builders, and navigation helpers.

import { workspaceUrlFor } from "./state-logic.js";

/** @type {readonly ["task", "chat", "log"]} */
export const JOB_DETAIL_TABS = ["task", "chat", "log"];

/** @typedef {"task" | "chat" | "log"} JobDetailTab */
/** @typedef {"queue" | "history"} JobDetailSource */

/**
 * @typedef {{
 *   source: JobDetailSource,
 *   workspace: string,
 *   jobNumber: string,
 *   queueNumber: string | null,
 *   tab: JobDetailTab,
 *   defaultTab: JobDetailTab,
 *   needsNormalize: boolean,
 *   canonicalHash: string,
 *   returnRoute: string,
 *   key: string,
 * }} JobDetailRoute
 */

/** @returns {string} */
export const currentHash = () => (typeof location !== "undefined" ? location.hash : "");

/** Navigate to a hash URL (pushes a browser history entry). @param {string} hash */
export function navigate(hash) {
  if (typeof location !== "undefined") location.hash = hash;
}

/** Replace the current hash URL without pushing a new history entry. @param {string} hash */
export function replaceRoute(hash) {
  if (typeof location !== "undefined") location.replace(hash);
}

/**
 * Parse a hash string (e.g. "#/w/default/chat/12?foo=bar") into decoded segments and query params.
 * @param {string} [hash]
 * @returns {{ raw: string, path: string, parts: string[], query: URLSearchParams }}
 */
export function parseHash(hash = currentHash()) {
  const raw = String(hash || "").replace(/^#\/?/, "");
  const qIndex = raw.indexOf("?");
  const path = qIndex >= 0 ? raw.slice(0, qIndex) : raw;
  const query = new URLSearchParams(qIndex >= 0 ? raw.slice(qIndex + 1) : "");
  const parts = path.split("/").map((segment) => {
    try { return decodeURIComponent(segment); } catch (_) { return segment; }
  });
  return { raw, path, parts, query };
}

/** Build a hash URL for a specific workspace: `#/w/<workspace>/<part>[/<id>]`. */
export function workspaceRoute(workspace, part, id) {
  return workspaceUrlFor(workspace, part, id);
}

/** Build a child hash URL by appending an encoded segment to a base list hash. */
export function subRoute(baseHash, segment) {
  return segment === undefined || segment === null ? baseHash : `${baseHash}/${encodeURIComponent(segment)}`;
}

/**
 * Build a Run History Job Detail hash URL: `#/w/<workspace>/history/<jobNumber>/<tab>`.
 * @param {string} workspace
 * @param {string | number} jobNumber
 * @param {JobDetailTab} [tab="task"]
 */
export function historyJobRoute(workspace, jobNumber, tab = "task") {
  return subRoute(workspaceRoute(workspace, "history", jobNumber), tab);
}

/**
 * Build a Queue Job Detail hash URL: `#/w/<workspace>/queue/<queueNumber>/job/<jobNumber>/<tab>`.
 * @param {string} workspace
 * @param {string | number} queueNumber
 * @param {string | number} jobNumber
 * @param {JobDetailTab} [tab="chat"]
 */
export function queueJobRoute(workspace, queueNumber, jobNumber, tab = "chat") {
  return `${workspaceRoute(workspace, "queue", queueNumber)}/job/${encodeURIComponent(jobNumber)}/${encodeURIComponent(tab)}`;
}

/**
 * Parse Run History or Queue Job Detail route segments into a unified Job Detail context.
 * History: `w/<ws>/history/<job>[/<tab>]` (default `task`).
 * Queue:   `w/<ws>/queue/<queue>/job/<job>[/<tab>]` (default `chat`).
 * @param {string[]} parts
 * @returns {JobDetailRoute | null}
 */
export function parseJobDetailRoute(parts) {
  if (parts[0] !== "w" || !parts[1]) return null;
  const workspace = parts[1];
  const area = parts[2];
  if (area === "history" && parts[3]) {
    const jobNumber = parts[3];
    const defaultTab = "task";
    const rawTab = parts[4] || "";
    const valid = JOB_DETAIL_TABS.includes(/** @type {JobDetailTab} */ (rawTab));
    const tab = /** @type {JobDetailTab} */ (valid ? rawTab : defaultTab);
    return {
      source: "history",
      workspace,
      jobNumber,
      queueNumber: null,
      tab,
      defaultTab,
      needsNormalize: !valid || parts.length > 5,
      canonicalHash: historyJobRoute(workspace, jobNumber, tab),
      returnRoute: workspaceRoute(workspace, "history"),
      key: `${workspace}|history||${jobNumber}`,
    };
  }
  if (area === "queue" && parts[3] && parts[4] === "job" && parts[5]) {
    const queueNumber = parts[3];
    const jobNumber = parts[5];
    const defaultTab = "chat";
    const rawTab = parts[6] || "";
    const valid = JOB_DETAIL_TABS.includes(/** @type {JobDetailTab} */ (rawTab));
    const tab = /** @type {JobDetailTab} */ (valid ? rawTab : defaultTab);
    return {
      source: "queue",
      workspace,
      jobNumber,
      queueNumber,
      tab,
      defaultTab,
      needsNormalize: !valid || parts.length > 7,
      canonicalHash: queueJobRoute(workspace, queueNumber, jobNumber, tab),
      returnRoute: workspaceRoute(workspace, "queue", queueNumber),
      key: `${workspace}|queue|${queueNumber}|${jobNumber}`,
    };
  }
  return null;
}

/** @type {{ key: string, switchTab: (tab: JobDetailTab) => void } | null} */
let activeTabSwitcher = null;

/**
 * Register an in-place tab switcher for the currently mounted Job Detail screen.
 * Returns a cleanup callback that clears the registration if it is still active.
 * @param {string} key
 * @param {(tab: JobDetailTab) => void} switchTab
 * @returns {() => void}
 */
export function registerTabSwitcher(key, switchTab) {
  const entry = { key, switchTab };
  activeTabSwitcher = entry;
  return () => {
    if (activeTabSwitcher === entry) activeTabSwitcher = null;
  };
}

/**
 * Switch tabs in place if the active screen matches `key` (same workspace, source, queue, and job).
 * @param {string} key
 * @param {JobDetailTab} tab
 * @returns {boolean}
 */
export function trySwitchActiveTab(key, tab) {
  if (!activeTabSwitcher || activeTabSwitcher.key !== key) return false;
  activeTabSwitcher.switchTab(tab);
  return true;
}

/** Build a top-level Agents hash URL: `#/agents/<section>[/<id>]`. */
export function agentsRoute(section, id) {
  return subRoute(`#/agents/${encodeURIComponent(section)}`, id);
}

/** Build a top-level System Settings hash URL: `#/settings/<page>[/<id>]`. */
export function systemSettingsRoute(page, id) {
  return subRoute(`#/settings/${encodeURIComponent(page)}`, id);
}

/** Build a Knowledge or Notes hash URL. */
export function knowledgeRoute(kind = "knowledge") {
  return kind === "notes" ? "#/knowledge?type=note" : "#/knowledge";
}

/** Extract the open chat number string from a hash ("" if not on a specific chat route). */
export function chatNumberFromHash(hash = currentHash()) {
  const { parts } = parseHash(hash);
  return parts[0] === "w" && parts[2] === "chat" ? (parts[3] || "") : "";
}

/** Whether the hash points to the New Chat screen (`#/w/<ws>/chat`). */
export function isNewChatHash(hash = currentHash()) {
  const { parts } = parseHash(hash);
  return parts[0] === "w" && parts[2] === "chat" && !parts[3];
}

/** Whether the hash points to any Settings screen (`#/settings/...` or `#/w/<ws>/settings/...`). */
export function isSettingsHash(hash = currentHash()) {
  const { parts } = parseHash(hash);
  return parts[0] === "settings" || (parts[0] === "w" && parts[2] === "settings");
}
