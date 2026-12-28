import { api, apiItems } from "./api.js";
import {
  WORKSPACE_KEY,
  canFor,
  inWorkspace,
  listPath,
  pickWorkspaceName,
  queuePath,
  taskPath,
  workspacePath,
  workspaceUrlFor,
} from "./state-logic.js";

export { WORKSPACE_KEY, inWorkspace, listPath, queuePath, taskPath, workspacePath };

/**
 * @typedef {import("../../../../../docs/generated/api-v1.d.ts").MeResponse} MeResponse
 * @typedef {import("../../../../../docs/generated/api-v1.d.ts").WorkspaceResponse} WorkspaceResponse
 * @typedef {import("../../../../../docs/generated/api-v1.d.ts").CapabilitiesResponse} CapabilitiesResponse
 * @typedef {import("../../../../../docs/generated/api-v1.d.ts").QueueResponse} QueueResponse
 * @typedef {import("../../../../../docs/generated/api-v1.d.ts").ClientPreferencesResponse} ClientPreferencesResponse
 */

/** @type {MeResponse | null} */
export let me = null; // who is asking: { name, role, workspaces } ("*" is every workspace)

/** @type {WorkspaceResponse[]} */
export let workspaces = [];          // the workspaces this person can see (not archived)

/** @type {string | null} */
export let currentWorkspace = null;  // the one chosen in the side menu

// Whether the credential holds at least `need` ("viewer", "user", or "admin"), scoped to `workspace` when given.
// The server decides in the end; this only decides what the screens offer.
/**
 * @param {string} need
 * @param {string | null} [workspace]
 * @returns {boolean}
 */
export function can(need, workspace = currentWorkspace) {
  return canFor(me, need, workspace);
}

/** @param {string} name */
export function rememberWorkspace(name) {
  setCurrentWorkspace(String(name));  // v1 addresses a Workspace by its immutable name
  try { sessionStorage.setItem(WORKSPACE_KEY, currentWorkspace); } catch (_) { /* memory only */ }
}

// Server capabilities discovered on bootstrap (GET /capabilities).
/** @type {CapabilitiesResponse | null} */
export let capabilities = null;

/** @returns {Promise<CapabilitiesResponse | null>} */
export async function loadCapabilities() {
  if (capabilities) return capabilities;
  try { setCapabilities(await api("GET", "/capabilities")); } catch (_) { /* keep null */ }
  return capabilities;
}

// Built-in Web UI client preferences (GET /client-preferences/towaflow.web): Background automation is off until enabled.
/** @type {{ language: string, background_automation: boolean }} */
export let preferences = { language: "en", background_automation: false };

/** @returns {boolean} */
export const backgroundAutomation = () => preferences.background_automation === true;

/** @type {boolean} */
let preferencesLoaded = false;

// Reads the preferences again; says whether Background automation changed, which redraws the screens. A failed read keeps what is known.
/** @returns {Promise<boolean>} */
export async function loadPreferences() {
  const before = backgroundAutomation();
  try {
    const found = await api("GET", "/client-preferences/towaflow.web");
    const values = found?.values || {};
    setPreferences({
      language: typeof values.language === "string" ? values.language : "en",
      background_automation: values.background_automation === true,
    });
    preferencesLoaded = true;
  } catch (_) { /* keep the last known */ }
  return backgroundAutomation() !== before;
}

/** @type {QueueResponse[]} */
export let workspaceQueues = [];  // the queues of the current workspace, in the order of creation (the sidebar lists them)

/** @type {boolean} */
let workspacesLoaded = false;

/** @returns {Promise<void>} */
export async function loadWorkspaces() {
  setWorkspaces(await apiItems("/workspaces"));
  let wanted = currentWorkspace;
  try { wanted = wanted || sessionStorage.getItem(WORKSPACE_KEY); } catch (_) { /* memory only */ }
  setCurrentWorkspace(pickWorkspaceName(workspaces, wanted));
  setWorkspaceQueues(currentWorkspace === null ? [] : (await api("GET", listPath(currentWorkspace, "queues"))).items);
  workspacesLoaded = true;
}

// Loads capabilities, workspaces, and preferences once per session (re-fetched when explicitly invalidated or changed).
/** @returns {Promise<void>} */
export async function ensureBootstrap() {
  const tasks = [];
  if (!capabilities) tasks.push(loadCapabilities());
  if (!workspacesLoaded) tasks.push(loadWorkspaces());
  if (!preferencesLoaded) tasks.push(loadPreferences());
  if (tasks.length) await Promise.all(tasks);
}

// Addresses: #/w/<workspace>/<chat|tasks|history|settings|queue>[/<id, number or tab>], #/settings/<page>
/**
 * @param {string} part
 * @param {string | number | null} [id]
 * @returns {string}
 */
export function workspaceUrl(part, id) {
  return workspaceUrlFor(currentWorkspace, part, id);
}
/** @param {CapabilitiesResponse | null} value */
export function setCapabilities(value) { capabilities = value; }
/** @param {{ language: string, background_automation: boolean }} value */
export function setPreferences(value) {
  preferences = value;
  if (typeof document !== "undefined" && document.documentElement) {
    document.documentElement.lang = value?.language || "en";
  }
}
/** @type {Set<() => void>} */
const sessionClearListeners = new Set();

/**
 * Registers a callback invoked whenever the authenticated session is cleared (`setMe(null)`).
 * @param {() => void} listener
 * @returns {() => void}
 */
export function onSessionClear(listener) {
  sessionClearListeners.add(listener);
  return () => { sessionClearListeners.delete(listener); };
}

/** @param {MeResponse | null} value */
export function setMe(value) {
  me = value;
  if (value === null) {
    workspacesLoaded = false;
    preferencesLoaded = false;
    chatDraft = null;
    for (const listener of sessionClearListeners) listener();
  }
}
/** @param {WorkspaceResponse[]} value */
export function setWorkspaces(value) { workspaces = value; }
/** @param {string | null} value */
export function setCurrentWorkspace(value) { currentWorkspace = value; }
/** @param {QueueResponse[]} value */
export function setWorkspaceQueues(value) { workspaceQueues = value; }


/** @type {{ text: string, agentToolName: string | null, presetId?: number | null } | null} */
let chatDraft = null;
/** @param {string | { text?: string, agentToolName?: string | null, presetId?: number | null }} draft */
export function setChatDraft(draft) {
  if (typeof draft === "string") {
    chatDraft = draft ? { text: draft, agentToolName: null, presetId: undefined } : null;
    return;
  }
  chatDraft = draft
    ? {
      text: String(draft.text || ""),
      agentToolName: draft.agentToolName ?? null,
      presetId: draft.presetId,
    }
    : null;
}
/** @returns {{ text: string, agentToolName: string | null, presetId?: number | null } | null} */
export function consumeChatDraft() { const draft = chatDraft; chatDraft = null; return draft; }
