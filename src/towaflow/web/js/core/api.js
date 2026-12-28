/**
 * @typedef {import("../../../../../docs/generated/api-v1.d.ts").ErrorField} ErrorField
 */

export class ApiError extends Error {
  /**
   * @param {string} message
   * @param {string} code
   * @param {number} status
   * @param {ErrorField[]} [fields]
   * @param {Record<string, any> | null} [current]
   */
  constructor(message, code, status, fields = [], current = null) {
    super(message);
    this.code = code;
    this.status = status;
    this.fields = fields;  // [{ name, message }]: the request fields the server says the problem is in
    this.current = current;  // a 412 precondition conflict carries the stored document
  }
}

// Reads (GET) belong to the screen that asked for them: leaving the screen, or routing again, aborts the ones still
// in flight, and an aborted request ends as an AbortError that nobody shows. Writes are never aborted: a save or a
// delete the person started must reach the server whatever screen they are on when it answers.
let screen = new AbortController();

/** Abort in-flight GET requests for the previous screen. */
export function newScreen() { screen.abort(); screen = new AbortController(); }

/**
 * @param {unknown} error
 * @returns {boolean}
 */
export function isAbort(error) { return /** @type {{ name?: string } | null | undefined} */ (error)?.name === "AbortError"; }

const aborted = () => new DOMException("The screen was left.", "AbortError");

// A whole list from a paged endpoint: fetch page 1 of 500, then remaining pages in bounded parallel batches in order.
const API_ITEMS_CONCURRENCY = 4;
/**
 * @param {string} path
 * @param {{ concurrency?: number }} [options]
 * @returns {Promise<any[]>}
 */
export async function apiItems(path, { concurrency = API_ITEMS_CONCURRENCY } = {}) {
  const join = path.includes("?") ? "&" : "?";
  const first = await api("GET", `${path}${join}page_size=500`);
  const items = [...first.items];
  const totalPages = Number(first.total_pages) || 1;
  const batchSize = Math.max(1, Math.floor(concurrency) || API_ITEMS_CONCURRENCY);
  for (let start = 2; start <= totalPages; start += batchSize) {
    const pages = [];
    for (let page = start; page < start + batchSize && page <= totalPages; page++) {
      pages.push(api("GET", `${path}${join}page_size=500&page=${page}`));
    }
    const responses = await Promise.all(pages);
    for (const res of responses) items.push(...res.items);
  }
  return items;
}

// `signal` (reads only) lets a list drop its own request when a newer one replaces it; leaving the screen aborts it too.
/**
 * @param {string} method
 * @param {string} path
 * @param {unknown} [body]
 * @param {{ signal?: AbortSignal, headers?: Record<string, string>, persistent?: boolean }} [options]
 * @returns {Promise<any>}
 */
export async function api(method, path, body, { signal: own, headers: extraHeaders, persistent = false } = {}) {
  const screenSignal = persistent ? null : screen.signal;
  const signal = method === "GET" ? (own && screenSignal ? AbortSignal.any([screenSignal, own]) : (own || screenSignal || undefined)) : undefined;
  const headers = { ...(body === undefined ? {} : { "Content-Type": "application/json" }), ...(extraHeaders || {}) };
  const response = await fetch("/api/v1" + path, {
    method,
    signal,
    credentials: "same-origin",
    headers,
    body: body === undefined ? undefined : JSON.stringify(body),
  });
  let data = null;
  try { data = await response.json(); } catch (error) { if (isAbort(error)) throw error; /* empty body */ }
  if (signal?.aborted) throw aborted();  // answered just as the screen was left: the answer is no longer wanted
  if (response.status === 401) {
    unauthorizedHandler?.();
  }
  if (!response.ok) {
    const error = data?.error;
    const current = error?.details?.current || error?.current || null;
    throw new ApiError(error?.message || response.statusText || "Request failed", error?.code || "request_failed", response.status, error?.fields || [], current);
  }
  return data;
}

/** @type {(() => void) | null} */
let unauthorizedHandler = null;

/** @type {((message: string) => void) | null} */
let attemptErrorHandler = null;

/** @param {(() => void) | null} handler */
export function setUnauthorizedHandler(handler) { unauthorizedHandler = handler; }

/** @param {((message: string) => void) | null} handler */
export function setAttemptErrorHandler(handler) { attemptErrorHandler = handler; }

/**
 * @template T
 * @param {() => Promise<T>} fn
 * @returns {Promise<T | undefined>}
 */
export async function attempt(fn) {
  try {
    return await fn();
  } catch (error) {
    if (!isAbort(error)) {
      const message = error instanceof Error ? error.message : String(error);
      if (attemptErrorHandler) attemptErrorHandler(message);
      else console.error(message);
    }
    return undefined;
  }
}

// Cleanup callbacks registered by the active screen; leaving the screen stops all of them.
/** @type {Set<() => void>} */
const stoppers = new Set();

/**
 * Registers a cleanup callback run when leaving the current screen (`stopWatching`).
 * Returns an idempotent unregister function.
 * @param {() => void} stop
 * @returns {() => void}
 */
export function registerStopper(stop) {
  stoppers.add(stop);
  return () => { stoppers.delete(stop); };
}

export function stopWatching() {
  const active = [...stoppers];
  stoppers.clear();
  active.forEach((stop) => stop());
}
