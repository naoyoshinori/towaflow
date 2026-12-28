// Unit tests for core/api.js request lifecycle, bounded paging, error handling, and stoppers.

import test, { afterEach } from "node:test";
import assert from "node:assert/strict";

import {
  ApiError,
  api,
  apiItems,
  attempt,
  isAbort,
  newScreen,
  registerStopper,
  setAttemptErrorHandler,
  setUnauthorizedHandler,
  stopWatching,
} from "../../src/towaflow/web/js/core/api.js";

const originalFetch = globalThis.fetch;

afterEach(() => {
  globalThis.fetch = originalFetch;
  setUnauthorizedHandler(null);
  setAttemptErrorHandler(null);
  stopWatching();
  newScreen();
});

/**
 * Create a minimal Response-like object for fetch stubs.
 * @param {{ ok?: boolean, status?: number, statusText?: string, body?: unknown }} opts
 */
function fakeResponse({ ok = true, status = 200, statusText = "OK", body = null } = {}) {
  return {
    ok,
    status,
    statusText,
    async json() {
      if (body === undefined) throw new SyntaxError("empty body");
      return body;
    },
  };
}

test("ApiError preserves structured fields and isAbort identifies AbortError", () => {
  const current = { content: "stored" };
  const err = new ApiError("Conflict", "conflict", 412, [{ name: "content", message: "stale" }], /** @type {any} */ (current));
  assert.ok(err instanceof Error);
  assert.equal(err.message, "Conflict");
  assert.equal(err.code, "conflict");
  assert.equal(err.status, 412);
  assert.deepEqual(err.fields, [{ name: "content", message: "stale" }]);
  assert.deepEqual(err.current, current);

  assert.equal(isAbort(new DOMException("aborted", "AbortError")), true);
  assert.equal(isAbort({ name: "AbortError" }), true);
  assert.equal(isAbort(new Error("other")), false);
  assert.equal(isAbort(null), false);
  assert.equal(isAbort(undefined), false);
});

test("registerStopper and stopWatching drain snapshot safely even when stoppers mutate registration", () => {
  /** @type {string[]} */
  const calls = [];
  let unregisterA = () => {};
  unregisterA = registerStopper(() => {
    calls.push("a");
    unregisterA();
    // Registering during stopWatching must not run in the same sweep.
    registerStopper(() => calls.push("late"));
  });
  const unregisterB = registerStopper(() => calls.push("b"));
  unregisterB();
  unregisterB(); // idempotent
  registerStopper(() => calls.push("c"));

  stopWatching();
  assert.deepEqual(calls, ["a", "c"]);

  // The stopper registered during the first sweep runs on the next sweep.
  stopWatching();
  assert.deepEqual(calls, ["a", "c", "late"]);
});

test("api sets headers, surfaces ApiError details, and invokes unauthorized handler on 401", async () => {
  /** @type {Array<{ url: string, init: any }>} */
  const requests = [];
  globalThis.fetch = /** @type {any} */ (async (url, init) => {
    requests.push({ url: String(url), init });
    if (String(url).includes("/ok-post")) {
      return fakeResponse({ body: { id: 1 } });
    }
    if (String(url).includes("/unauth")) {
      return fakeResponse({
        ok: false,
        status: 401,
        statusText: "Unauthorized",
        body: { error: { code: "unauthorized", message: "Sign in required" } },
      });
    }
    return fakeResponse({
      ok: false,
      status: 412,
      statusText: "Precondition Failed",
      body: {
        error: {
          code: "conflict",
          message: "Stale revision",
          fields: [{ name: "content", message: "changed" }],
          details: { current: { content: "latest" } },
        },
      },
    });
  });

  const ok = await api("POST", "/ok-post", { title: "Hi" }, { headers: { "X-Custom": "1" } });
  assert.deepEqual(ok, { id: 1 });
  assert.equal(requests[0].url, "/api/v1/ok-post");
  assert.equal(requests[0].init.credentials, "same-origin");
  assert.equal(requests[0].init.headers["Content-Type"], "application/json");
  assert.equal(requests[0].init.headers["X-Custom"], "1");
  assert.equal(requests[0].init.body, JSON.stringify({ title: "Hi" }));
  assert.equal(requests[0].init.signal, undefined);

  let unauthCalls = 0;
  setUnauthorizedHandler(() => {
    unauthCalls += 1;
  });
  await assert.rejects(
    () => api("GET", "/unauth"),
    (err) => err instanceof ApiError && err.status === 401 && err.code === "unauthorized",
  );
  assert.equal(unauthCalls, 1);

  await assert.rejects(
    () => api("PUT", "/conflict", { content: "old" }),
    (err) =>
      err instanceof ApiError &&
      err.status === 412 &&
      err.code === "conflict" &&
      err.fields.length === 1 &&
      err.current?.content === "latest",
  );
});

test("newScreen aborts in-flight GETs but preserves persistent GETs and writes", async () => {
  /** @type {Array<{ url: string, signal: AbortSignal | undefined }>} */
  const seen = [];
  globalThis.fetch = /** @type {any} */ (async (url, init) => {
    seen.push({ url: String(url), signal: init?.signal });
    // Simulate a response arriving right after newScreen() aborted the screen signal.
    if (String(url).includes("/slow-get")) {
      newScreen();
      return fakeResponse({ body: { stale: true } });
    }
    return fakeResponse({ body: { ok: true } });
  });

  await assert.rejects(() => api("GET", "/slow-get"), (err) => isAbort(err));
  assert.equal(seen[0].signal?.aborted, true);

  const persistent = await api("GET", "/persistent-get", undefined, { persistent: true });
  assert.deepEqual(persistent, { ok: true });
  assert.equal(seen[1].signal, undefined);

  const write = await api("POST", "/write", { x: 1 });
  assert.deepEqual(write, { ok: true });
  assert.equal(seen[2].signal, undefined);
});

test("apiItems fetches remaining pages in bounded parallel batches and preserves page order", async () => {
  let inFlight = 0;
  let maxInFlight = 0;
  /** @type {string[]} */
  const urls = [];

  globalThis.fetch = /** @type {any} */ (async (url) => {
    const s = String(url);
    urls.push(s);
    inFlight += 1;
    maxInFlight = Math.max(maxInFlight, inFlight);
    try {
      const parsed = new URL(s, "http://localhost");
      const page = Number(parsed.searchParams.get("page") || "1");
      // Resolve higher pages faster within each batch to verify result ordering.
      await new Promise((resolve) => setTimeout(resolve, (6 - page) * 5));
      return fakeResponse({
        body: {
          items: [`p${page}-a`, `p${page}-b`],
          total_pages: 5,
        },
      });
    } finally {
      inFlight -= 1;
    }
  });

  const items = await apiItems("/workspaces/demo/tasks?status=open", { concurrency: 2 });
  assert.deepEqual(items, ["p1-a", "p1-b", "p2-a", "p2-b", "p3-a", "p3-b", "p4-a", "p4-b", "p5-a", "p5-b"]);
  assert.equal(maxInFlight, 2);
  assert.equal(urls[0], "/api/v1/workspaces/demo/tasks?status=open&page_size=500");
  assert.equal(urls[1], "/api/v1/workspaces/demo/tasks?status=open&page_size=500&page=2");
  assert.equal(urls.length, 5);
});

test("attempt returns values, routes non-abort errors, and suppresses AbortError", async () => {
  /** @type {string[]} */
  const messages = [];
  setAttemptErrorHandler((msg) => messages.push(msg));

  assert.equal(await attempt(async () => 42), 42);
  assert.equal(
    await attempt(async () => {
      throw new Error("save failed");
    }),
    undefined,
  );
  assert.equal(
    await attempt(async () => {
      throw new DOMException("aborted", "AbortError");
    }),
    undefined,
  );

  assert.deepEqual(messages, ["save failed"]);
});
