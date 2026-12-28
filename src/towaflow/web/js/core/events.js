// Change notifications (docs/design/web-api.md): one Server-Sent Events stream for the whole page.
// A screen says what it shows with `watch({ workspace, areas }, refresh)`; `refresh` runs when the Daemon reports a
// change in one of those areas, and on every reconnect (events may have been lost). While the stream is refused or
// closed (`429`, signed out) the watchers read again every 30 seconds, so the screens do not go stale.
import { registerStopper } from "./api.js";

const watchers = new Set();
let source = null;
let greeted = false;       // the first hello needs no refresh: every screen has just read its data
let downSince = null;
let downTimer = null;
let slowTimer = null;     // the slow refresh while the stream is closed
let reconnectTimer = null;
let reconnectAttempts = 0;
const connectionListeners = new Set();
const pending = new Set();
let pauseDepth = 0;  // reference-counted pause while an interactive popup menu is open

const DOWN_NOTICE_MS = 30000;
const SLOW_REFRESH_MS = 30000;
const RECONNECT_BASE_MS = 2000;
const RECONNECT_MAX_MS = 30000;

const stopSlowRefresh = () => { clearInterval(slowTimer); slowTimer = null; };
const stopReconnect = () => { clearTimeout(reconnectTimer); reconnectTimer = null; };

const areaMatches = (watcher, change, area) => {
  if (!change.areas.includes(area)) return false;
  const want = watcher.targets?.[area];
  const got = change.targets?.[area];
  if (!Array.isArray(want) || !want.length || !Array.isArray(got)) return true;
  return want.some((id) => got.includes(id));
};

// workspace: a Workspace name, "*" for any Workspace, or null for System-wide data (agents, workflows, tokens, audit).
const matches = (watcher, change) => {
  if (change.workspace === null || change.workspace === undefined) {
    return watcher.workspace === null && watcher.areas.some((area) => areaMatches(watcher, change, area));
  }
  const mine = watcher.workspace === "*" || watcher.workspace === change.workspace;
  return mine && watcher.areas.some((area) => areaMatches(watcher, change, area));
};

const run = (watcher) => {
  if (document.hidden || pauseDepth > 0) { pending.add(watcher); return; }   // defer while hidden or a menu is open
  Promise.resolve().then(watcher.refresh).catch((error) => console.debug("refresh failed", error));
};

function flushPending() {
  if (document.hidden || pauseDepth > 0) return;
  const waiting = [...pending]; pending.clear();
  waiting.forEach((watcher) => { if (watchers.has(watcher)) run(watcher); });
}

export function pauseRefreshes() { pauseDepth += 1; }

export function resumeRefreshes() {
  if (pauseDepth > 0) pauseDepth -= 1;
  flushPending();
}

const connected = (up) => {
  if (up) {
    downSince = null;
    reconnectAttempts = 0;
    clearTimeout(downTimer); downTimer = null;
    stopSlowRefresh();
    stopReconnect();
  } else if (downSince === null) {
    downSince = Date.now();
    downTimer = setTimeout(() => connectionListeners.forEach((listener) => listener(false)), DOWN_NOTICE_MS);
  }
  if (up) connectionListeners.forEach((listener) => listener(true));
};

function open() {
  if (source || typeof EventSource === "undefined") return;
  stopReconnect();
  source = new EventSource("/api/v1/events", { withCredentials: true });
  source.addEventListener("hello", () => {
    connected(true);
    if (greeted) watchers.forEach(run); else greeted = true;
  });
  source.addEventListener("change", (event) => {
    let change;
    try { change = JSON.parse(event.data); } catch (_) { return; }
    watchers.forEach((watcher) => { if (matches(watcher, change)) run(watcher); });
  });
  source.onerror = () => {
    connected(false);
    if (source && source.readyState === EventSource.CLOSED) {   // refused (signed out, too many streams): try again later
      source = null;
      if (slowTimer === null) slowTimer = setInterval(() => watchers.forEach(run), SLOW_REFRESH_MS);
      if (reconnectTimer === null && watchers.size) {
        const delay = Math.min(RECONNECT_MAX_MS, RECONNECT_BASE_MS * (2 ** Math.min(reconnectAttempts, 4)));
        reconnectAttempts += 1;
        reconnectTimer = setTimeout(() => { reconnectTimer = null; if (watchers.size) open(); }, delay);
      }
    }
  };
}

export function watch(spec, refresh) {
  const watcher = {
    workspace: spec.workspace === undefined ? null : spec.workspace,
    areas: spec.areas,
    targets: spec.targets || null,
    refresh,
  };
  watchers.add(watcher);
  const stop = () => { watchers.delete(watcher); pending.delete(watcher); };
  registerStopper(stop);   // leaving the screen stops the watch
  open();
  return stop;
}

// Tell the shell when the stream has been down long enough to say so.
export function onConnection(listener) {
  connectionListeners.add(listener);
  return () => connectionListeners.delete(listener);
}

export function closeEvents() {
  if (source) { source.close(); source = null; }
  watchers.clear(); pending.clear(); greeted = false; pauseDepth = 0;
  clearTimeout(downTimer); downTimer = null; downSince = null;
  reconnectAttempts = 0;
  stopReconnect();
  stopSlowRefresh();
}

document.addEventListener("visibilitychange", () => { flushPending(); });

// Read once now, then again whenever the watched areas change.
export function watchNow(spec, refresh) {
  const guarded = () => Promise.resolve().then(refresh);
  guarded().catch((error) => console.debug("refresh failed", error));
  return watch(spec, guarded);
}
